"""
feishu_ws.py - 飞书长连接（WebSocket）消息接入层

用官方 lark-oapi SDK 的 lark.ws.Client 建立长连接，替代 task_engine.py 的
3 秒轮询（fs.list_messages）方式。事件推送近实时（<500ms），免公网 IP。

依赖:
  - lark-oapi (pip install lark-oapi -U)
  - 环境变量 Fs_App_ID / Fs_App_Secret（飞书开发者后台「凭证与基础信息」）

用法（独立测试 daemon）:
  python feishu_ws.py                 # 启动长连接，收到消息打印回显
  python feishu_ws.py --echo          # 收到消息自动回复原文（echo 测试）

作为库调用（供 task_engine.py 集成）:
  from feishu_ws import FeishuWSClient
  cli = FeishuWSClient(on_message=my_handler)   # my_handler(chat_id, msg_dict)
  cli.start()                                   # 阻塞运行
"""
import os
import sys
import json
import argparse
from pathlib import Path

# Windows 终端编码兼容
if sys.platform == "win32":
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass


# ================================
# Lark SDK 日志过滤
# ================================
def _quiet_lark_logs(level="WARNING"):
    """屏蔽 Lark SDK 的噪音日志。

    长连接断线/重连时，lark-oapi 会打出大量 [Lark] INFO/ERROR 日志
    （connected / disconnected / reconnect / receive message loop exit 等），
    这些属于正常连接生命周期，并非程序错误。把 lark logger 整体级别调高，
    只保留 WARNING 及以上，即可避免刷屏。
    """
    import logging

    # lark_oapi 内部使用的 logger 名称前缀（含 "lark"、"lark_oapi"）
    for name in ("lark", "lark_oapi"):
        logging.getLogger(name).setLevel(getattr(logging, level, logging.WARNING))
        # 防止 SDK 的 logger 向上传播到 root 时又打印一遍
        logging.getLogger(name).propagate = False


# 模块导入时即生效（供 task_engine.py 直接 import 复用）
_quiet_lark_logs("WARNING")


# ================================
# 凭证读取（环境变量）
# ================================
def load_credentials():
    """从环境变量读取 App ID / App Secret。"""
    app_id = os.environ.get("Fs_App_ID", "").strip()
    app_secret = os.environ.get("Fs_App_Secret", "").strip()
    if not app_id or not app_secret:
        raise RuntimeError(
            "缺少飞书应用凭证：请设置环境变量 Fs_App_ID 和 Fs_App_Secret\n"
            "（飞书开发者后台 -> 凭证与基础信息 -> 应用凭证）"
        )
    return app_id, app_secret


# ================================
# 事件 -> 内部消息字典转换
# ================================
def _content_to_text(message_type, content):
    """把飞书事件的 content（JSON 字符串）转成纯文本。

    content 形如 {"text":"你好"} 或 {"text":"@_user_1 你好"}。
    返回纯文本（不含 @ 占位符），供 handle_message 的 extract_display_text 复用。
    """
    if not content:
        return ""
    if message_type == "text":
        try:
            obj = json.loads(content)
            text = obj.get("text", "")
            # 去掉 @_user_N 占位符
            import re
            text = re.sub(r"@_user_\d+", "", text).strip()
            return text
        except (json.JSONDecodeError, AttributeError):
            return content
    # 非 text 类型（post/image/interactive 等）：保留原始 content 字符串
    return content


def event_to_msg(data):
    """把飞书 P2ImMessageReceiveV1 事件转成 handle_message 期望的 msg 字典。

    msg 字典需包含字段（对齐 lark-cli 的 list_messages 返回结构）:
      - message_id
      - msg_type           (text/post/image/interactive/...)
      - content            (纯文本或原始 content 字符串)
      - create_time        (毫秒时间戳字符串)
      - sender.id          (发送者 open_id / app_id)
      - sender.sender_type ("user" / "app")
    """
    event = data.event
    sender = event.sender
    message = event.message

    # sender_type: 飞书原生是 "user" 或 "app"
    sender_type = getattr(sender, "sender_type", "") or ""
    # sender_id: 优先 open_id，其次 user_id，再次 app 场景下的 app_id
    sid = getattr(sender.sender_id, "open_id", "") or \
          getattr(sender.sender_id, "user_id", "") or \
          getattr(sender.sender_id, "union_id", "") or ""

    message_type = getattr(message, "message_type", "") or ""
    raw_content = getattr(message, "content", "") or ""
    text = _content_to_text(message_type, raw_content)

    return {
        "message_id": getattr(message, "message_id", "") or "",
        "msg_type": message_type,
        "content": text,
        "create_time": str(getattr(message, "create_time", "") or ""),
        "chat_id": getattr(message, "chat_id", "") or "",
        "sender": {
            "id": sid,
            "sender_type": sender_type,
        },
    }


# ================================
# 长连接客户端封装
# ================================
class FeishuWSClient:
    """飞书长连接客户端。

    on_message: 回调函数，签名 on_message(msg_dict) -> None。
        msg_dict 是 event_to_msg 转换后的内部消息字典（含 chat_id、sender、content 等）。
    """

    def __init__(self, on_message=None, log_level=None):
        import lark_oapi as lark

        self._lark = lark
        self.app_id, self.app_secret = load_credentials()
        self.on_message = on_message
        self.log_level = log_level or lark.LogLevel.INFO

        # 构建事件处理器：注册「接收消息」事件 im.message.receive_v1
        self.event_handler = (
            lark.EventDispatcherHandler.builder("", "")
            .register_p2_im_message_receive_v1(self._on_receive_v1)
            .build()
        )

    def _on_receive_v1(self, data):
        """接收消息事件回调。"""
        try:
            msg = event_to_msg(data)
            if self.on_message:
                self.on_message(msg)
        except Exception as e:
            print(f"  [长连接] 处理消息事件异常: {e}", flush=True)

    def start(self):
        """启动长连接客户端（阻塞，直到进程结束）。"""
        cli = self._lark.ws.Client(
            self.app_id,
            self.app_secret,
            event_handler=self.event_handler,
            log_level=self.log_level,
        )
        print(f"  长连接启动中: app_id={self.app_id}", flush=True)
        cli.start()


# ================================
# 发送消息（SDK 版）
# ================================
def send_text(chat_id, text, client=None):
    """用 lark-oapi SDK 发送文本消息到指定群聊/单聊。

    返回 (bool, dict)。client 可选：若已有一个 lark.Client 实例可复用；
    否则每次调用临时创建（用于测试 daemon）。
    """
    import lark_oapi as lark
    from lark_oapi.api.im.v1 import CreateMessageRequest, CreateMessageRequestBody

    app_id, app_secret = load_credentials()

    if client is None:
        client = lark.Client.builder() \
            .app_id(app_id) \
            .app_secret(app_secret) \
            .log_level(lark.LogLevel.INFO) \
            .build()

    content = json.dumps({"text": text}, ensure_ascii=False)
    request = CreateMessageRequest.builder() \
        .receive_id_type("chat_id") \
        .request_body(
            CreateMessageRequestBody.builder()
            .receive_id(chat_id)
            .msg_type("text")
            .content(content)
            .build()
        ) \
        .build()

    try:
        response = client.im.v1.message.create(request)
        if response.success():
            return True, {"message_id": response.data.message_id}
        return False, {"error": f"code={response.code}, msg={response.msg}"}
    except Exception as e:
        return False, {"error": str(e)}


# ================================
# 独立测试 daemon
# ================================
def _run_test_daemon(echo=False):
    """独立运行：长连接收消息并打印；--echo 时自动回复原文。"""
    import lark_oapi as lark

    app_id, app_secret = load_credentials()

    # 复用发送用的 client（SDK 的 REST client，供 echo 回复）
    send_client = lark.Client.builder() \
        .app_id(app_id) \
        .app_secret(app_secret) \
        .log_level(lark.LogLevel.INFO) \
        .build()

    def handle(msg):
        sender_type = msg["sender"]["sender_type"]
        sid = msg["sender"]["id"]
        chat_id = msg["chat_id"]
        text = msg["content"]
        label = f"Bot({sid[:8]})" if sender_type == "app" else f"User({sid[:8]})"
        print(f"  [消息] {label}: {text}", flush=True)

        if echo and chat_id and text:
            ok, res = send_text(chat_id, f"echo: {text}", client=send_client)
            if ok:
                print(f"    [已回复] {text[:40]}", flush=True)
            else:
                print(f"    [回复失败] {res.get('error')}", flush=True)

    ws = FeishuWSClient(on_message=handle, log_level=lark.LogLevel.INFO)
    print("=" * 50, flush=True)
    print(f"  飞书长连接测试 daemon 启动", flush=True)
    print(f"  app_id: {app_id}", flush=True)
    print(f"  模式: {'echo 自动回复' if echo else '仅打印回显'}", flush=True)
    print(f"  提示: 在群里发消息即可看到回显；Ctrl+C 退出", flush=True)
    print("=" * 50, flush=True)
    try:
        ws.start()
    except KeyboardInterrupt:
        print("\n  长连接已停止", flush=True)


def main():
    parser = argparse.ArgumentParser(description="飞书长连接测试 daemon")
    parser.add_argument("--echo", action="store_true", help="收到消息自动回复原文（echo 测试）")
    args = parser.parse_args()
    _run_test_daemon(echo=args.echo)


if __name__ == "__main__":
    main()
