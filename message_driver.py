# -*- coding: utf-8 -*-
"""
message_driver.py - 报文直接驱动任务（接口定义层）

职责：把飞书群里的「纯 JSON 事件报文」识别出来，路由到任务类型，并映射成
task_engine.create_task 所需的 fields 字典。与「先定义→登记」表单通道并行，
在 create_task 处汇合，下游调度/执行/查询全部复用。

报文契约（上游：Google Apps Script 的 youtube_favorite_trigger，飞书 text 消息）：
  {"event":"youtube.favorite","type":"save",...,"video":{...}}

设计约束（对齐 task_configs.json 的任务类型）：
  1. 字段「收窄映射」：只映射任务类型表单声明过的字段，避免污染 tasks.json。
     视频侧额外元数据以 _meta_ 前缀挂到 fields，供发布适配器可选读取。
  2. execute_time 报文里没有 → 不填，由 create_task 默认「立即执行」。
  3. 识别判据：能 json.loads 且含 event 键且 event 在支持的集合内，足够严格，
     不会把普通聊天文本误判成报文。

路由规则（唯一业务规则，改这里即可）：
  playlistName == "share" 且 isLikedByMe == True  -> yt_download_and_publish（下载+发布）
  playlistName == "share" 且 isLikedByMe == False -> yt_download（仅下载）
  其余一律不处理（返回 None）。
"""
import json

# 支持的 event 集合（未来可扩展）
SUPPORTED_EVENTS = {"youtube.favorite"}

# 路由结果：标识 -> 任务类型标识（对齐 task_configs.json 里的「标识」）
TASK_DOWNLOAD = "yt_download"
TASK_PUBLISH = "yt_download_and_publish"

# 触发发布的 playlistName 与点赞开关
PUBLISH_PLAYLIST = "share"


def is_event_message(text):
    """判断一条消息文本是否为合法的驱动报文。

    判据：能成功 json.loads 且为 dict 且含 event 键且 event 在支持集合内。
    返回 (bool, payload)。payload 仅当判定为报文时才有意义。
    """
    if not text:
        return False, None
    s = text.strip()
    # 快速预筛：报文是紧凑 JSON，以 { 开头（可容忍前后有空白）
    if not s.startswith("{"):
        return False, None
    try:
        obj = json.loads(s)
    except (json.JSONDecodeError, ValueError):
        return False, None
    if not isinstance(obj, dict):
        return False, None
    if obj.get("event") not in SUPPORTED_EVENTS:
        return False, None
    return True, obj


def resolve_task_type(payload):
    """据报文字段路由到任务类型标识；不处理时返回 None。"""
    if not isinstance(payload, dict):
        return None
    if payload.get("event") != "youtube.favorite":
        return None

    playlist_name = (payload.get("playlistName") or "").strip()
    if playlist_name != PUBLISH_PLAYLIST:
        return None  # 非 share 不处理

    video = payload.get("video") or {}
    is_liked = bool(video.get("isLikedByMe"))
    return TASK_PUBLISH if is_liked else TASK_DOWNLOAD


def map_fields(payload):
    """把报文映射为 create_task 的 fields 字典（收窄到表单声明字段 + _meta_ 元数据）。

    对齐 task_configs.json：
      yt_download 表单字段: video_url / title / description / tags / execute_time
      yt_download_and_publish 表单字段: video_url / title / description / tags /
                                        publish_time / execute_time
    这里统一产出全集，未声明的字段 create_task 不会引用，无害。
    """
    video = payload.get("video") or {}

    fields = {
        "video_url": video.get("url", ""),
        "title": video.get("title", ""),
        "description": _build_description(payload, video),
        "tags": _build_tags(payload),
        # execute_time 故意不填 → create_task 默认立即执行
    }

    # 视频元数据以 _meta_ 前缀挂载，供发布适配器 / 日志可选读取，不进命令行占位符
    for k in ("id", "channel", "channelId", "publishedAt", "duration",
              "durationReadable", "viewCount", "likeCount", "commentCount",
              "thumbnail", "ratedByMe"):
        if k in video:
            fields[f"_meta_{k}"] = video.get(k, "")

    # 顶层报文元数据
    for k in ("type", "action", "source", "playlistId", "playlistName",
              "collectedAt", "collectedAtLocal"):
        if k in payload:
            fields[f"_meta_{k}"] = payload.get(k, "")

    return fields


def _build_description(payload, video):
    """拼一段发布用描述（报文已不含 description 字段，用频道+时长兜底）。"""
    parts = []
    channel = video.get("channel", "")
    duration = video.get("durationReadable", "")
    if channel:
        parts.append(f"来源：{channel}")
    if duration:
        parts.append(f"时长：{duration}")
    return "\n".join(parts)


def _build_tags(payload):
    """从 playlistName 派生标签，供发布时附加 #标签。"""
    playlist_name = (payload.get("playlistName") or "").strip()
    if playlist_name:
        return f"#{playlist_name}"
    return ""


def drive(payload):
    """顶层入口：报文 -> (task_type_ident, fields) 或 (None, None)。

    task_engine.handle_message 直接调用此函数即可完成「报文驱动」。
    返回 None 表示「不处理此报文」（非 share 或非法），调用方应静默忽略。
    """
    task_ident = resolve_task_type(payload)
    if not task_ident:
        return None, None
    return task_ident, map_fields(payload)
