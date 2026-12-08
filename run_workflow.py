# -*- coding: utf-8 -*-
"""
workflow-engine · B 流程配置型公版引擎（v2.0.0）

职责：解释一份 JSON 工作流配置，按「定位特征 → 动作 → 门控断言」执行；
引擎内不含任何业务步骤名。换应用只换配置，不改本文件。

运行:
    python run_workflow.py --config <配置.json>            # 执行
    python run_workflow.py --config <配置.json> --check    # 静态校验，不点鼠标
    python run_workflow.py --config <配置.json> --report r.json   # 结构化报告
    python run_workflow.py --version                       # 版本与能力清单
    wfx --config <配置.json>                               # PATH 垫片（wfx.cmd）

扩展规范（新增字段必须四步齐）:
    1. 在 STEP_FIELDS 登记字段名、取值说明、稳定级
    2. 实现并保持默认值 = 旧行为（老配置不改也能跑）
    3. 在 check_config 里加静态校验规则（形状/依赖/模板存在性）
    4. 留一条正样本与一条负样本配置，证明"能跑通"和"能被拦住"
"""

import sys
import io
import os
import time
import ctypes
import json
import argparse
import glob
import re

# 修复 Windows 终端中文编码
if sys.platform == "win32":
    sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding="utf-8")
    ctypes.windll.kernel32.SetConsoleOutputCP(65001)

import win32gui
import win32con
import win32process
import win32api
import psutil
from PIL import ImageGrab
import pyautogui
import pyperclip

# 导入模板匹配模块
from template_matcher import find_text, draw_results


# ===== 配置文件路径 =====
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_WF = os.path.join(SCRIPT_DIR, "wf.json")

# ===== 公版引擎：版本与能力登记（新增字段必须在此登记，否则 --check 会报未知字段）=====
ENGINE_NAME = "workflow-engine"
ENGINE_VERSION = "2.4.3"

# 字段名 -> (取值说明, 稳定级)
# 稳定 = 多个实验在役；实验 = 仅单实验验证，接口可能调整
STEP_FIELDS = {
    "步骤": ("编号，字符串或数字，同一配置内唯一", "稳定"),
    "描述": ("人读说明，只用于日志", "稳定"),
    "点位图": ("模板文件名（相对模板目录）；空=本步不定位", "稳定"),
    "选点": ("中心点/左上角/左下角/右上角/右下角/{x,y}", "稳定"),
    "动作": ("见 ACTIONS", "稳定"),
    "文本输入": ("输入到当前焦点的文本", "稳定"),
    "点击后等待": ("秒", "稳定"),
    "截屏标志": ("'0'/'1'，1=动作后重取一帧", "稳定"),
    "滚屏": ("半屏数，正=上、负=下；滚哪由「滚动点位」决定", "稳定"),
    "滚动点位": ("[x,y] 滚动前把指针移到这里；两值都≤1=窗口相对比例，否则绝对像素", "实验"),
    "失败处理": ("中止/跳过，默认跳过", "稳定"),
    "截屏范围": ("窗口/屏幕", "稳定"),
    "目标进程": ("仅 动作=确保前台 使用，默认取进程名", "稳定"),
    "候选筛选": ("并列排序键，元素 x+/x-/y+/y-", "稳定"),
    "必要点位": ("[模板, 最大重试, 间隔秒] 正向门控", "稳定"),
    "消失点位": ("[模板, 最大重试, 间隔秒] 反向门控", "稳定"),
    "稳定点位": ("[模板, 连续次数, 间隔秒] 位置稳定门控", "稳定"),
    "稳定超时": ("秒，默认 20", "稳定"),
    "稳定最少候选": ("整数，默认 1", "实验"),
    "必要文本": ("[最短字符数, 最大重试, 间隔秒] 内容门控", "稳定"),
    "聚焦点位": ("候选模板数组，按序尝试", "稳定"),
    "聚焦可选": ("true=候选全未命中不中止", "稳定"),
    "聚焦后等待": ("秒", "稳定"),
    "文本裁剪至": ("回读剪切哨兵，遇该串即截断", "稳定"),
    "粘贴重试": ("次数", "稳定"),
    "粘贴前等待": ("秒", "稳定"),
    "文本来源": ("文件路径（相对模板目录），会 strip", "稳定"),
    "前缀文本路径": ("可选：拼在正文前的文件（不 strip，换行原样保留）", "稳定"),
    "后缀文本路径": ("可选：拼在正文后的文件（不 strip，换行原样保留）", "稳定"),
    "剪贴板落盘": ("文件路径（相对模板目录）", "稳定"),
    "复制落盘": ("文件路径（相对模板目录）", "稳定"),
    "最短长度": ("整数，回读/剪贴板最小字符数", "稳定"),
    "按键": ("pyautogui 键名，如 enter/esc", "稳定"),
    "跳过条件": ("剪贴板够长＝已有足够内容则跳过本步（兜底通道用）", "实验"),
    "剪贴板阈值": ("整数，配合「跳过条件=剪贴板够长」，默认 120", "实验"),
    "起点点位图": ("动作=拖选：起点锚点模板；空=用本步点位结果", "实验"),
    "起点偏移": ("[dx,dy] 相对起点锚点中心的像素偏移", "实验"),
    "终点点位图": ("动作=拖选：终点锚点模板（必填）", "实验"),
    "终点偏移": ("[dx,dy] 相对终点锚点中心的像素偏移", "实验"),
    "拖选后复制": ("true=拖选完立刻 Ctrl+C 并按最短长度校验", "实验"),
    "清洗行": ("正则数组：落盘前删除整行匹配的行（如富内容卡片上的 UI 文案）", "实验"),
    "补救动作": ("必要点位每轮未命中时执行的扰动：切换窗口状态 / 滚动再回；可给数组循环用", "实验"),
    "补救等待": ("秒，扰动后的额外等待，默认 0.8", "实验"),
    "循环": ("循环块键：值=次数，配合同级「步骤」数组；加载时展开为 r1.x、r2.x。"
             "实际轮数可能被顶层「截止时间」提前截断", "实验"),
    "剪贴板不得等于": ("字符串数组：保存剪贴板时若与这些文件内容相同即判失败（串味检测）；支持 *?[ 通配符", "实验"),
    "选取规则": ("字符串数组：按邻域特征剔除同款元素，元素 左邻空白[:pad:gap:limit] / 横带左[:ratio] / 右邻图标>=[:n]；门控与定位同时生效；过滤后为空即失败", "实验"),
    "窗口状态": ("动作=确保窗口状态 的目标态，默认 最大化", "实验"),
    "点击后校验剪贴板": ("整数：动作=单击 点击后校验剪贴板字符数，不足则重试（界面复制按钮写剪贴板是异步的）", "实验"),
    "点击重试": ("次数，默认 1；配合「点击后校验剪贴板」", "实验"),
}

CONFIG_FIELDS = {
    "说明": ("自由文本", "稳定"),
    "进程名": ("窗口所属进程名（不含 .exe）", "稳定"),
    "模板目录": ("相对配置文件所在目录，或绝对路径", "稳定"),
    "截屏范围": ("窗口/屏幕，步骤可覆盖", "稳定"),
    "文本裁剪至": ("步骤级默认值", "稳定"),
    "工作流": ("步骤数组", "稳定"),
    "窗口终态": ("{进程名, 状态}：运行结束（含中止路径）后校验并修复窗口状态，不达成则退出码 1", "实验"),
    "截止时间": ("\"HH:MM\"（24 小时制）。优先级高于「循环」次数：进入下一轮前若当前时刻已达该值，"
             "结束本循环块剩余轮次，循环块之外的步骤照常执行", "实验"),
}

ACTIONS = ("", "单击", "回车", "按键", "确保前台", "复制", "清空输入框", "粘贴文本", "保存剪贴板",
           "拖选", "清空剪贴板", "切换窗口状态", "确保窗口状态")

# 运行报告：--report 落盘。单进程 CLI，用模块级容器，避免给 execute_workflow 加回调参数。
REPORT = {"步骤": []}
REC = {}  # 当前步骤的记录（与 REPORT["步骤"] 中同一对象，就地更新）


# 文件选择对话框等系统弹窗同属目标进程（WeChatAppEx），若被当作主窗口，
# 会导致截图区域与「窗口→屏幕」坐标换算整体偏移，必须排除。
DIALOG_CLASS = "#32770"
DIALOG_TITLES = {"打开", "另存为", "浏览", "选择文件夹", "打开文件"}


def load_config(config_path):
    """读取 JSON 配置文件"""
    with open(config_path, "r", encoding="utf-8") as f:
        return json.load(f)


DEADLINE_RE = re.compile(r"([01]?\d|2[0-3]):([0-5]\d)")


def parse_deadline(v):
    """把「截止时间」HH:MM（24 小时制）解析成当天第几分钟 0..1439；缺省/非法返回 None。

    只支持同一天内的绝对时刻，不做跨天：23:50 启动配 00:30 会按「已过」处理
    （即循环只跑 1 轮），这是有意的——跨天语义会让人误以为「等到明天」。
    """
    if v is None:
        return None
    m = DEADLINE_RE.fullmatch(str(v).strip())
    if not m:
        return None
    return int(m.group(1)) * 60 + int(m.group(2))


def now_minutes():
    """当前本地时刻的「当天第几分钟」，与 parse_deadline 同一量纲。"""
    t = time.localtime()
    return t.tm_hour * 60 + t.tm_min


def fmt_minutes(m):
    return f"{m // 60:02d}:{m % 60:02d}"


def _subst_r(v, r):
    """递归替换循环占位符：{r}=当前轮次，{prev}=上一轮（第 1 轮为 0，对应文件通常不存在）。

    {prev} 是为「串味检测」准备的：第 r 轮的产物不能等于第 r-1 轮的产物，
    而在展开时才知道 r 是多少，只能在字符串层面表达。
    """
    if isinstance(v, str):
        return v.replace("{r}", str(r)).replace("{prev}", str(r - 1))
    if isinstance(v, list):
        return [_subst_r(x, r) for x in v]
    if isinstance(v, dict):
        return {k: _subst_r(x, r) for k, x in v.items()}
    return v


def expand_loops(config):
    """把工作流里的 {"循环": N, "步骤": [...]} 展开成线性步骤（v2.2.0）。

    为什么在执行前展开、而不是在执行器里加循环控制流：
      1. --check 与执行看到同一份步骤，循环体里的字段错误不会漏校验；
      2. 报告编号变成 r1.4 / r2.4，能直接看出「第 2 轮比第 1 轮慢多少」；
      3. 断点续跑、单步调试沿用既有机制，不需要第二套语义。

    约定：循环体里的 {r} 在展开时替换为轮次号（1..N），用于「每轮产物要落在不同文件」
    这类字段（剪贴板落盘、文本来源、描述）。
    """
    flow = config.get("工作流")
    if not isinstance(flow, list):
        return config, 0
    out, expanded = [], 0
    for kid, item in enumerate(flow):
        if not (isinstance(item, dict) and "循环" in item):
            out.append(item)
            continue
        try:
            n = int(item.get("循环") or 0)
        except (TypeError, ValueError):
            n = 0
        body = item.get("步骤") or []
        if n <= 0 or not isinstance(body, list) or not body:
            # 参数非法时留一个必定中止的占位步骤，让 --check/执行给出明确原因，
            # 而不是静默跳过整块（静默跳过会让后续步骤在错误前提下继续跑）
            out.append({"步骤": item.get("步骤", "L?"),
                        "描述": "循环块参数非法：「循环」需为正整数、「步骤」需为非空数组",
                        "失败处理": "中止"})
            continue
        for r in range(1, n + 1):
            for st in body:
                if not isinstance(st, dict):
                    continue
                new = {k: _subst_r(v, r) for k, v in st.items()}
                sid = str(st.get("步骤", "")).strip()
                new["步骤"] = f"r{r}.{sid}" if sid else f"r{r}.{len(out) + 1}"
                # v2.4.0 内部戳：给执行器提供「这一轮属于哪个循环块、第几轮」，
                # 用于「截止时间」在轮次边界检查并跳过剩余轮次。
                # 下划线开头 = 引擎内部字段，check_config 会跳过、用户不应手写。
                new["_循环"] = kid
                new["_轮次"] = r
                # v2.4.1：记录「展开前含 { } 占位符」的字段名。
                # 为什么必须盖戳：{r} 在这一行就被替换成具体数字了，check_config 再也
                # 看不到 "{r}"，"{" in path 的判断永远为假 —— 产物路径（如
                # run/rt_db_r{r}.txt → run/rt_db_r1.txt）首次运行前不存在时会被误报 error。
                ph = [k for k, v in st.items() if isinstance(v, str) and "{" in v]
                if ph:
                    new["_占位"] = ph
                out.append(new)
                expanded += 1
    config["工作流"] = out
    return config, expanded


def is_dialog_window(hwnd):
    """是否为文件选择对话框一类的系统弹窗（类名 #32770 或常见对话框标题）。"""
    try:
        if win32gui.GetClassName(hwnd) == DIALOG_CLASS:
            return True
        return win32gui.GetWindowText(hwnd) in DIALOG_TITLES
    except Exception:
        return False


def find_window_by_process(target_proc):
    """通过进程名查找主窗口，返回按面积降序的 [(hwnd, title, pid, area)]。

    - 排除文件选择对话框（同属目标进程、类名 #32770、标题「打开」等）；
    - 按窗口面积降序排列，调用方取 [0] 即主窗口：EnumWindows 的枚举顺序
      不保证主窗口在前，只按顺序取第一个会偶发选错窗口。
    """
    found = []
    target_name = target_proc.lower().replace(".exe", "")

    def callback(hwnd, _):
        if not win32gui.IsWindowVisible(hwnd):
            return
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return
        if is_dialog_window(hwnd):
            return                      # 跳过文件对话框等弹窗
        try:
            _, pid = win32process.GetWindowThreadProcessId(hwnd)
            if psutil.pid_exists(pid):
                proc_name = psutil.Process(pid).name().lower().replace(".exe", "")
                if proc_name == target_name:
                    l, t, r, b = win32gui.GetWindowRect(hwnd)
                    area = max(0, (r - l) * (b - t))
                    found.append((hwnd, title, pid, area))
        except Exception:
            pass

    win32gui.EnumWindows(callback, None)
    found.sort(key=lambda it: it[3], reverse=True)
    return found


def bring_to_front_and_maximize(hwnd):
    """将窗口前置并最大化"""
    win32gui.SetWindowPos(
        hwnd, win32con.HWND_TOPMOST, 0, 0, 0, 0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
    )
    time.sleep(0.1)
    win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
    time.sleep(0.2)
    win32gui.ShowWindow(hwnd, win32con.SW_MAXIMIZE)
    time.sleep(0.2)
    win32gui.SetWindowPos(
        hwnd, win32con.HWND_NOTOPMOST, 0, 0, 0, 0,
        win32con.SWP_NOMOVE | win32con.SWP_NOSIZE
    )
    try:
        win32gui.SetForegroundWindow(hwnd)
    except Exception:
        pass
    time.sleep(0.3)


def capture_and_save(hwnd, save_path):
    """截取窗口并保存（保留旧签名，供既有调用点使用）"""
    rect = win32gui.GetWindowRect(hwnd)
    img = ImageGrab.grab(bbox=rect)
    img.save(save_path)
    return save_path


def capture_scope(hwnd, save_path, scope="窗口"):
    """按范围截屏并返回「截图原点」，用于把匹配坐标换算为屏幕绝对坐标。

    - scope="窗口"：截目标窗口（含标题栏与阴影），原点 = 窗口左上角（可能为负值）；
    - scope="屏幕"：截整个桌面，原点 = (0, 0)。

    为什么需要屏幕范围：任务栏图标、桌面图标这类目标不属于任何窗口，
    窗口截图里根本不存在，只能用整屏帧定位。
    """
    if scope == "屏幕":
        img = ImageGrab.grab().convert("RGB")
        origin = (0, 0)
    else:
        rect = win32gui.GetWindowRect(hwnd)
        img = ImageGrab.grab(bbox=rect).convert("RGB")
        origin = (rect[0], rect[1])
    img.save(save_path)
    return origin


def resolve_template_dir(config, config_path=None):
    """模板目录解析：显式 `模板目录` > 默认 `脚本目录/进程名`。

    相对路径以**配置文件所在目录**为基准，这样一份配置连同它的模板可以整体搬到别处，
    不必再把模板塞进执行器脚本所在目录（旧行为，B 形态此前只能这样）。
    """
    tpl = str(config.get("模板目录", "") or "")
    if not tpl:
        return os.path.join(SCRIPT_DIR, config["进程名"])
    if not os.path.isabs(tpl):
        base = os.path.dirname(os.path.abspath(config_path)) if config_path else SCRIPT_DIR
        tpl = os.path.join(base, tpl)
    return tpl


def is_foreground(proc_name):
    """当前前台窗口是否属于指定进程（忽略 .exe 与大小写）。"""
    h = win32gui.GetForegroundWindow()
    try:
        _, pid = win32process.GetWindowThreadProcessId(h)
        name = psutil.Process(pid).name().lower().replace(".exe", "")
        return name == proc_name.lower().replace(".exe", "")
    except Exception:
        return False


def read_clipboard_all():
    """全选 + 复制当前焦点控件，返回剪贴板文本（用于内容回读断言）。"""
    pyperclip.copy("")
    pyautogui.hotkey("ctrl", "a")
    time.sleep(0.15)
    pyautogui.hotkey("ctrl", "c")
    time.sleep(0.45)
    return pyperclip.paste()


def clip_text(txt, sentinel):
    """按「内容结束哨兵」截断回读文本。

    为什么必须有：`Ctrl+A` 在 contenteditable 里选中的是整个编辑器容器，而不是正文，
    复制结果会连带容器内的固定 UI 文案（页脚免责提示、「恢复原文」按钮标签等）。
    实测同一操作两次分别得到 122 字符（纯正文）与 184 字符（正文 + 页脚 + 按钮），
    数量与内容都不稳定 —— 用它做断言必然误判。哨兵取页面上一句固定文案，
    正文里不会出现，因此可以可靠地界定正文结束位置。
    """
    if not sentinel:
        return txt
    i = txt.find(sentinel)
    return txt[:i].rstrip() if i >= 0 else txt


def clean_lines(txt, pats):
    """按正则列表删除整行。用于剥掉富内容卡片上的 UI 文案（「预览」「查看代码」等）。"""
    if not pats:
        return txt
    import re as _re
    out = []
    dropped = 0
    for line in txt.splitlines():
        if any(_re.search(p, line.strip()) for p in pats):
            dropped += 1
            continue
        out.append(line)
    if dropped:
        print(f"  [清洗行] 删除 {dropped} 行（共 {len(pats)} 条规则）")
    return "\n".join(out)


def norm_text(s):
    """归一化文本：逐行去首尾空白、丢掉空行。

    串味比对用这个口径，而不是原始字符串相等：
    同一条消息经「复制按钮」和「拖选」两条通道拿到的换行/缩进不同，
    但内容是一回事，不该因此判成两段新内容。
    """
    return "\n".join(line.strip() for line in str(s).splitlines() if line.strip())


def step_fail(msg, on_fail):
    """统一的步骤失败出口。返回 True = 应当中止整个工作流。"""
    print(f"  [失败] {msg}")
    if REC:
        REC["结果"] = "中止" if on_fail == "中止" else "跳过"
        REC["原因"] = msg
    if on_fail == "中止":
        print("  → 失败策略为「中止」，终止工作流")
        return True
    print("  → 失败策略为「跳过」，继续下一步")
    return False


def parse_scroll_point(raw):
    """解析「滚动点位」原始值，返回 [x, y] 或 None。**纯函数**，--check 也用它，
    所以不能依赖 hwnd。

    两种写法靠量级自判，不新增字段区分：
      [0.5, 0.55]  两个值都 ≤1 → 窗口相对比例
      [640, 420]   否则          → 绝对屏幕像素
    """
    if raw is None or raw == "" or raw == []:
        return None
    if isinstance(raw, (list, tuple)):
        parts = [p for p in raw if str(p).strip() != ""]
    elif isinstance(raw, str):
        parts = [p for p in re.split(r"[,\s]+", raw.strip()) if p]
    else:
        return None
    if len(parts) != 2:
        return None
    try:
        return [float(x) for x in parts]
    except (TypeError, ValueError):
        return None


def resolve_scroll_point(step, hwnd):
    """把「滚动点位」换算成屏幕坐标 (x, y)；未配置返回 None。

    为什么优先用比例：最大化态与还原态的窗口矩形不同，绝对坐标配在一种状态上，
    换到另一种必偏 —— RT-DB 就因为混用两态坐标把复制图标误判成「点赞」，
    并在记录里写错了结论（已订正）。
    """
    vals = parse_scroll_point(step.get("滚动点位"))
    if vals is None:
        return None
    x, y = vals
    if -1 <= x <= 1 and -1 <= y <= 1:
        r = win32gui.GetWindowRect(hwnd)
        return (r[0] + (r[2] - r[0]) * x, r[1] + (r[3] - r[1]) * y)
    return (int(x), int(y))


def grab_region(point, size=(360, 280)):
    """抓点位周围一块灰度图（int16），供滚动前后差分比对。"""
    import numpy as np
    x0 = int(point[0]) - size[0] // 2
    y0 = int(point[1]) - size[1] // 2
    img = pyautogui.screenshot(region=(x0, y0, size[0], size[1])).convert("L")
    return np.asarray(img).astype(np.int16)


def region_diff(a, b):
    """两帧灰度平均绝对差（0–255）。页面真滚动过一般 >2，静止 <0.5。"""
    import numpy as np
    if a is None or b is None or a.shape != b.shape:
        return 0.0
    return float(np.mean(np.abs(a - b)))


def scroll_screen(scroll_value, hwnd, point=None):
    """
    按像素滚动屏幕
    正数: 向上滚动，负数: 向下滚动
    每 1 个单位 = 半屏（窗口高度 / 2 像素）

    使用 win32api mouse_event MOUSEEVENTF_WHEEL 发送滚轮事件。
    每次发送 WHEEL_DELTA(120) = 1 次完整滚轮点击。

    point: 显式滚动点位（屏幕坐标）。给了就**无条件**移过去 —— 语义是
    「我要滚这里」，与下面的兜底判据不是一回事。
    """
    MOUSEEVENTF_WHEEL = 0x0800
    WHEEL_DELTA = 120

    # 滚轮事件发给「鼠标指针下面的窗口/子区域」。上一步若是点任务栏唤起的应用，
    # 指针还停在任务栏上，滚轮会直接空转；指针落在窗口内但在侧栏上，滚的则是
    # 侧栏 —— 后者比空转更隐蔽：日志照打「已滚动」，消息区一动不动。
    _r = win32gui.GetWindowRect(hwnd)
    if point is not None:
        pyautogui.moveTo(int(point[0]), int(point[1]))
        # 移完必须停一下：指针移动要经过一次 WM_MOUSEMOVE 滚轮才会落到新区域。
        # 与「点击重试」里「先移到图标停一下再点」的成功率差异同源。
        time.sleep(0.12)
    else:
        _p = pyautogui.position()
        if not (_r[0] <= _p.x <= _r[2] and _r[1] <= _p.y <= _r[3]):
            pyautogui.moveTo((_r[0] + _r[2]) // 2, (_r[1] + _r[3]) // 2)
            time.sleep(0.1)

    # 获取窗口高度
    rect = win32gui.GetWindowRect(hwnd)
    window_height = rect[3] - rect[1]
    half_screen_pixels = window_height // 2

    # 计算总滚动像素
    total_pixels = scroll_value * half_screen_pixels

    # 获取系统滚轮设置: 每次滚轮点击滚动多少行
    try:
        buf = ctypes.c_int(0)
        ctypes.windll.user32.SystemParametersInfoW(104, 0, ctypes.byref(buf), 0)
        lines_per_notch = max(1, buf.value)
    except Exception:
        lines_per_notch = 3

    # 每行约 20 像素 → 每次滚轮点击约滚动 pixels_per_notch 像素
    pixels_per_notch = max(1, lines_per_notch * 20)

    # 计算需要多少次完整滚轮点击 + 余量
    num_notches = abs(total_pixels) // pixels_per_notch
    remainder_pixels = abs(total_pixels) % pixels_per_notch

    # 方向: 正数向上(正值), 负数向下(负值)
    direction = 1 if total_pixels > 0 else -1

    print(f"  [滚屏参数] 窗口高度={window_height}px, 半屏={half_screen_pixels}px")
    print(f"  [滚屏参数] 目标滚动={total_pixels}px, 每次滚轮≈{pixels_per_notch}px ({lines_per_notch}行×20px)")
    print(f"  [滚屏参数] 需发送 {num_notches} 次完整滚轮 + 余量{remainder_pixels}px")

    # 发送完整滚轮点击: 每次发 WHEEL_DELTA(120) * direction
    for i in range(num_notches):
        ctypes.windll.user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, WHEEL_DELTA * direction, 0)
        time.sleep(0.03)

    # 发送余量 (按比例换算为 partial delta)
    if remainder_pixels > 0:
        partial_delta = int(WHEEL_DELTA * remainder_pixels / pixels_per_notch)
        if partial_delta > 0:
            ctypes.windll.user32.mouse_event(MOUSEEVENTF_WHEEL, 0, 0, partial_delta * direction, 0)
            time.sleep(0.03)


def toggle_window_state(hwnd, proc_name=""):
    """点标题栏「还原/最大化」按钮，强制窗口重排一次。

    用途（CI-DB 实测）：豆包「最新 AI 回复」的操作栏有时不渲染，
    切一次窗口状态能让它重新排出来。

    两个必须踩过的坑：
    1. **先确保前台**。窗口失焦时第一次点击只用于激活窗口，按钮不响应 ——
       人工首跑时连点两次还原都没有反应，就是这个原因。
    2. **不要用 GetWindowPlacement 判当前状态**。窗口被最小化过之后它会返回 3
       （最小化标记），而窗口其实正显示为最大化，据此选偏移会点偏。
       最大化窗口的边框超出屏幕、top 必为负，用这个判更可靠。
    """
    if proc_name and not is_foreground(proc_name):
        try:
            win32gui.ShowWindow(hwnd, win32con.SW_SHOW)
            win32gui.SetForegroundWindow(hwnd)
        except Exception:
            pyautogui.click(win32gui.GetWindowRect(hwnd)[0] + 200,
                            win32gui.GetWindowRect(hwnd)[1] + 12)
        time.sleep(0.5)

    l, t, r, b = win32gui.GetWindowRect(hwnd)
    maxed = t < 0
    x, y = (r - 77, t + 25) if maxed else (r - 79, t + 20)
    print(f"    [切换窗口状态] 当前 {'最大化' if maxed else '还原'} → 点 ({x},{y})")
    pyautogui.click(x, y)
    time.sleep(0.9)
    l2, t2, r2, b2 = win32gui.GetWindowRect(hwnd)
    changed = (l2, t2, r2, b2) != (l, t, r, b)
    print(f"    [切换窗口状态] 切换后 rect=({l2},{t2},{r2},{b2}) 变化={changed}")
    return changed


def _find_main_window(proc_name):
    """按进程名找一个可见主窗口（用于「窗口终态」校验）。

    不按窗口尺寸过滤：最小化窗口的 rect 是 (-32000,-32000,-31840,-31972)，
    宽度只有 160，按尺寸筛会把它漏掉 —— 而「最小化了」恰恰最需要被修回来。
    """
    target = str(proc_name).lower().replace(".exe", "").strip()
    hits = []

    def cb(h, acc):
        if not win32gui.IsWindowVisible(h):
            return
        if not win32gui.GetWindowText(h):
            return
        try:
            _, pid = win32process.GetWindowThreadProcessId(h)
            name = psutil.Process(pid).name().lower().replace(".exe", "")
        except Exception:
            return
        if name == target:
            acc.append(h)

    try:
        win32gui.EnumWindows(cb, hits)
    except Exception:
        return 0
    return hits[0] if hits else 0


def is_maximized(hwnd):
    """窗口是否处于最大化状态。

    不用 GetWindowPlacement：窗口被最小化过之后它返回 3（最小化标记），
    而窗口其实显示为最大化，据此选按钮偏移会点偏（CI-DB 实测）。
    最大化窗口的边框超出屏幕，left/top 必为负 —— 这是唯一稳定的判据。
    实测：最大化 rect=(-8,-8,1374,736)，屏幕 1366x768。
    """
    try:
        l, t, r, b = win32gui.GetWindowRect(hwnd)
    except Exception:
        return False
    sw = win32api.GetSystemMetrics(0)
    sh = win32api.GetSystemMetrics(1)
    return t < 0 and l < 0 and r >= sw - 8 and b >= sh - 40


def ensure_maximized(hwnd, proc_name="", rounds=3, force=False):
    """确保窗口处于最大化；非最大化则切换并重试，返回是否达成。

    与「切换窗口状态」的区别：那个是「切一次，切到哪算哪」，可能停在还原态；
    这个是「有目标状态」，切完必须校验，不达成继续试。

    force=True 用于「当扰动使」的场景（补救动作）：窗口已经是最大化时也要
    真的切一遍（还原→最大化），否则调用变成空操作 —— 补救一轮什么都没动，
    却记成「已执行」，比不配补救更有欺骗性。
    """
    if force and is_maximized(hwnd):
        print("    [确保最大化] 已最大化，但作为补救必须真扰动 → 还原→最大化")
        toggle_window_state(hwnd, proc_name)   # 最大化 → 还原
        time.sleep(0.5)
        ok = ensure_maximized(hwnd, proc_name, rounds=rounds)
        print(f"    [确保最大化] 扰动后{'已回到最大化' if ok else '未能回到最大化'}")
        return ok

    for i in range(rounds):
        if is_maximized(hwnd):
            if i:
                print(f"    [确保最大化] 第 {i + 1} 轮达成")
            return True
        l, t, r, b = win32gui.GetWindowRect(hwnd)
        print(f"    [确保最大化] 第 {i + 1} 轮：rect=({l},{t},{r},{b}) 非最大化 → 切换")
        toggle_window_state(hwnd, proc_name)
        time.sleep(0.6)
    ok = is_maximized(hwnd)
    l, t, r, b = win32gui.GetWindowRect(hwnd)
    print(f"    [确保最大化] {'达成' if ok else '未达成（已试 %d 轮）' % rounds} rect=({l},{t},{r},{b})")
    return ok


def load_gray(png_path):
    """读灰度图（int16），供「左邻空白」这类邻域判据做像素统计。"""
    import numpy as np
    from PIL import Image
    return np.asarray(Image.open(png_path).convert("L")).astype(np.int16)


def apply_pick_rules(results, rules, gray, hwnd=None, verbose=True):
    """按「选取规则」过滤候选，只留下确定属于目标元素的那些。

    为什么需要：模板匹配只回答「屏幕上有没有这块像素」，不回答「这块像素属于谁」。
    豆包会话里用户消息与 AI 回复各有一枚复制图标，两者灰度可以完全相同
    （实测置信度都是 1.0000），几何量（候选筛选 y- 取最下）在同屏时能蒙对，
    在只剩一方时必然取错。布局语义才是判据：

        发送方（用户消息）  今天 18:47  [复制] …   ← 图标左侧有时间文字
        回复方（AI 回复）   [复制] [朗读] …  今天 18:47   ← 图标左侧为空白

    实测 48 个历史候选：回复方左邻暗列恒为 0，发送方 36–42，中间无样本。

    返回过滤后的列表；调用方必须把「空列表」当成「没有目标元素」处理，
    不允许回退到未过滤集合 —— 取一个错的等于把静默错误换成假成功。
    """
    if not rules or not results:
        return results if results else []

    win_l = win_w = None
    if hwnd is not None:
        try:
            l, t, r, b = win32gui.GetWindowRect(hwnd)
            win_l, win_w = l, max(1, r - l)
        except Exception:
            pass

    kept, dropped = [], []
    for m in results:
        cx, cy = m["中心点"]
        ok_all, details = True, []
        for rule in rules:
            parts = str(rule).split(":")
            name = parts[0]
            good = True
            try:
                if name == "左邻空白":
                    pad = int(parts[1]) if len(parts) > 1 else 90
                    gap = int(parts[2]) if len(parts) > 2 else 8
                    limit = int(parts[3]) if len(parts) > 3 else 5
                    band = gray[max(0, cy - 7):cy + 8, max(0, cx - pad):max(0, cx - gap)]
                    cols = int((band < 150).any(axis=0).sum()) if band.size else 0
                    good = cols < limit
                    details.append(f"左邻暗列={cols}(<{limit})")
                elif name == "横带左":
                    ratio = float(parts[1]) if len(parts) > 1 else 0.5
                    rel = (cx - win_l) / win_w if win_w else None
                    good = rel is not None and rel < ratio
                    details.append(f"相对x={'n/a' if rel is None else round(rel, 3)}(<{ratio})")
                elif name == "右邻图标>=":
                    need = int(parts[1]) if len(parts) > 1 else 2
                    span = int(parts[2]) if len(parts) > 2 else 420
                    seg = gray[cy - 7:cy + 8, cx + 18:cx + 18 + span]
                    cols = (seg < 150).any(axis=0).astype(int) if seg.size else []
                    cnt, run, gaprun = 0, False, 0
                    for v in cols:
                        if v:
                            run, gaprun = True, 0
                        elif run:
                            gaprun += 1
                            if gaprun > 6:
                                cnt, run, gaprun = cnt + 1, False, 0
                    if run:
                        cnt += 1
                    good = cnt >= need
                    details.append(f"右邻暗团={cnt}(>={need})")
                else:
                    details.append(f"未知规则[{name}]→放行")
            except Exception as e:
                details.append(f"规则[{name}]异常({e})→放行")
            if not good:
                ok_all = False
        (kept if ok_all else dropped).append((m, " · ".join(details)))

    if verbose:
        print(f"  [选取规则] {len(results)} 候选 → 保留 {len(kept)}，剔除 {len(dropped)}"
              f"   规则={' | '.join(str(r) for r in rules)}")
        for m, d in kept:
            print(f"    ✓ 中心点{m['中心点']} 置信度{m['置信度']:.4f}  {d}")
        for m, d in dropped:
            print(f"    ✗ 中心点{m['中心点']} 置信度{m['置信度']:.4f}  {d}")
    return [m for m, _ in kept]


REMEDIES = ("切换窗口状态", "滚动再回", "确保最大化")


def apply_remedy(kind, hwnd, proc_name="", step=None):
    """门控未命中时执行的一次扰动。kind 见 REMEDIES。

    「确保最大化」和「切换窗口状态」目的都是逼界面重排，区别是前者有目标状态：
    切完必须校验回到最大化，否则流程会在还原态继续跑，后续所有相对坐标判据失真。

    返回 True/False：**仅「滚动再回」会返回 False**，表示帧差判定「根本没滚动」。
    其余补救无法在自身内部判定有效性（窗口是否重排要看门控下一轮）。
    """
    if kind == "切换窗口状态":
        toggle_window_state(hwnd, proc_name)
    elif kind == "确保最大化":
        # 作为补救时必须 force：已最大化时也要真切一遍，否则「补救」是空操作
        ensure_maximized(hwnd, proc_name, force=True)
    elif kind == "滚动再回":
        # 向上滚离开视野、再滚回底部：操作栏会随内容重新渲染（CI-DB 实测有效）
        point = resolve_scroll_point(step or {}, hwnd)
        before = None
        if point is not None:
            print(f"    [滚动再回] 定点({int(point[0])},{int(point[1])}) 上滚 3 → 下滚 4 个半屏")
            pyautogui.moveTo(int(point[0]), int(point[1]))
            time.sleep(0.12)
            try:
                before = grab_region(point)
            except Exception as e:
                # 点位在屏幕外时 screenshot(region=负坐标) 会抛。校验失败不该让
                # 补救链崩掉 —— 但那句「跳过校验」必须打出来，否则等于静默放行。
                print(f"    [滚动再回] 抓帧失败，跳过有效性校验: {e}")
        else:
            print("    [滚动再回] 未配「滚动点位」：滚轮落到指针当前所在子区域"
                  "（指针若在侧栏，消息区不会动，日志却照打）")
        scroll_screen(3, hwnd, point)
        time.sleep(1.0)
        moved = None
        if before is not None:
            # 只校验「上滚」这一程。下滚是回位，本来就可能被边界 clamp 住，
            # 判它等于误杀「页面已在底部」这种合法状态。
            try:
                moved = region_diff(before, grab_region(point))
                print(f"    [滚动再回] 画面位移差分 {moved:.2f} → "
                      f"{'有效' if moved >= 2.0 else '未检测到滚动（点位可能不在可滚区域）'}")
            except Exception as e:
                print(f"    [滚动再回] 二次抓帧失败，跳过判定: {e}")
                moved = None
        scroll_screen(-4, hwnd, point)
        time.sleep(0.8)
        return True if moved is None else (moved >= 2.0)
    return True


def resolve_point(match, select_point):
    """
    根据选点参数从匹配结果中计算目标坐标。

    参数:
        match (dict): find_text 返回的单个匹配结果
        select_point: 选点配置，支持:
            None / "" / "中心点"  → 匹配区域中心点（默认）
            "左上角"             → 匹配区域左上角
            "左下角"             → 匹配区域左下角
            "右上角"             → 匹配区域右上角
            "右下角"             → 匹配区域右下角
            {"x": 10, "y": -5}  → 相对左上角偏移：右移10px、上移5px

    返回:
        (x, y) 目标坐标
    """
    x, y = match["左上角"]
    w, h = match["尺寸"]

    if select_point is None or select_point == "" or select_point == "中心点":
        return match["中心点"]
    elif select_point == "左上角":
        return (x, y)
    elif select_point == "左下角":
        return (x, y + h)
    elif select_point == "右上角":
        return (x + w, y)
    elif select_point == "右下角":
        return (x + w, y + h)
    elif isinstance(select_point, dict):
        return (x + select_point.get("x", 0), y + select_point.get("y", 0))
    else:
        print(f"  [警告] 未知选点值 '{select_point}'，回退到中心点")
        return match["中心点"]


def execute_workflow(config, config_path=None):
    """
    执行工作流:
    1. 查找目标进程窗口
    2. 前置并最大化
    3. 截屏保存到模板目录
    4. 遍历工作流步骤，定位点位并执行动作
    """
    global REC
    process_name = config["进程名"]
    workflow = config.get("工作流", [])

    REPORT.clear()
    REPORT.update({"引擎版本": ENGINE_VERSION, "配置": config_path, "进程名": process_name,
                   "开始": time.strftime("%Y-%m-%d %H:%M:%S"), "步骤": [], "结果": "未完成"})
    REC.clear()

    print(f"目标进程: {process_name}")
    print(f"工作流步骤数: {len(workflow)}")
    print("-" * 50)

    # 1. 查找进程窗口
    windows = find_window_by_process(process_name)
    if not windows:
        print(f"未找到 {process_name} 的窗口，请确认进程正在运行")
        REPORT["结果"] = "未找到窗口"
        success = False
        return success

    hwnd, title, pid, area = windows[0]
    print(f"找到窗口: {title} (句柄 {hwnd}, PID {pid}, 面积 {area})")
    if len(windows) > 1:
        print(f"  同进程另有 {len(windows) - 1} 个窗口，已按面积取最大者")
        for w in windows[1:]:
            print(f"    - 忽略: 「{w[1]}」句柄 {w[0]} 面积 {w[3]}")

    # 2. 前置并最大化
    print("正在前置并最大化窗口...")
    bring_to_front_and_maximize(hwnd)
    time.sleep(0.5)

    # 3. 准备模板目录与截屏
    process_dir = resolve_template_dir(config, config_path)
    os.makedirs(process_dir, exist_ok=True)
    default_scope = str(config.get("截屏范围", "窗口"))
    print(f"模板目录: {process_dir}")
    print(f"默认截屏范围: {default_scope}")

    def shot(scope):
        """取一帧并存盘，返回 (路径, 截图原点)。每步都重取，避免复用过期帧。"""
        suffix = "屏幕" if scope == "屏幕" else "窗口"
        p = os.path.join(process_dir, f"{process_name}-{suffix}.png")
        origin = capture_scope(hwnd, p, scope)
        return p, origin

    screenshot_path, shot_origin = shot(default_scope)
    print(f"截图已保存: {screenshot_path}（原点 {shot_origin}）")

    # 4. 遍历工作流步骤
    print("\n开始执行工作流...")
    print("=" * 50)
    success = True

    # 4.0 截止时间（v2.4.0）：优先级高于「循环」次数，在轮次边界检查。
    #     语义 = 第 1 轮无条件执行，进入第 r 轮（r>=2）前若已过截止时刻，
    #     则本循环块剩余轮次全部跳过，循环块之外的步骤（收尾/落盘）照常执行。
    dl_raw = config.get("截止时间")
    dl_min = parse_deadline(dl_raw)
    stop_kid = stop_round = None   # 已触发截止的循环块 / 该块已完成的轮数
    checked = {}                   # kid -> 已检查过的轮次号
    if dl_raw is not None and dl_min is None:
        print(f"[截止] 配置值非法 {dl_raw!r}，已忽略（应为 HH:MM，24 小时制）")
    elif dl_min is not None:
        print(f"[截止] 截止时间 {fmt_minutes(dl_min)}，当前 {fmt_minutes(now_minutes())}，"
              f"每轮开始前检查")
        if now_minutes() >= dl_min:
            print(f"[截止] 警告：当前 {fmt_minutes(now_minutes())} 已晚于截止时间，"
                  f"各循环块只会执行第 1 轮")

    for step in workflow:
        # ---- 4.0.1/4.0.2 截止时间闸门：必须排在所有字段解析之前 ----
        _kid = step.get("_循环")
        _rnd = step.get("_轮次")
        if _kid is not None:
            # 4.0.1 该块已触发截止：剩余轮次登记为「跳过」。登记而不是静默略过，
            #      是为了报告里能数出「少跑了哪几轮」，否则事后无法区分
            #      「配置就是 2 轮」和「配了 5 轮但到点停了」。
            if stop_kid == _kid and _rnd > stop_round:
                if REC:
                    REC["耗时"] = round(time.time() - REC.get("开始", time.time()), 2)
                REPORT["步骤"].append({"步骤": step.get("步骤"), "描述": step.get("描述", ""),
                                       "动作": step.get("动作", ""), "开始": time.time(),
                                       "结果": "跳过", "原因": "已过截止时间",
                                       "置信度": None, "耗时": 0.0})
                continue
            # 4.0.2 轮次边界：每进入新的一轮查一次时钟。
            #      checked 存「上次检查的轮次号」，不能用 `kid not in checked`
            #      ——那样第 2 轮查完后再也不查，截止时间只在第 2 轮生效一次。
            if _rnd >= 2 and checked.get(_kid) != _rnd:
                checked[_kid] = _rnd
                if dl_min is not None and now_minutes() >= dl_min:
                    stop_kid, stop_round = _kid, _rnd - 1
                    REPORT["截止触发"] = True
                    print(f"\n[截止] 当前 {fmt_minutes(now_minutes())} ≥ 截止 "
                          f"{fmt_minutes(dl_min)}，结束循环（已完成 {_rnd - 1} 轮，"
                          f"第 {_rnd} 轮起跳过）")
                    if REC:
                        REC["耗时"] = round(time.time() - REC.get("开始", time.time()), 2)
                    REPORT["步骤"].append({"步骤": step.get("步骤"),
                                           "描述": step.get("描述", ""),
                                           "动作": step.get("动作", ""), "开始": time.time(),
                                           "结果": "跳过", "原因": "已过截止时间",
                                           "置信度": None, "耗时": 0.0})
                    continue
            # 记录实际进入的轮数（多循环块时按块分别记）
            _rd = REPORT.setdefault("循环轮数", {})
            _rd[str(_kid)] = max(_rd.get(str(_kid), 0), _rnd)

        step_num = step.get("步骤", "?")
        desc = step.get("描述", "")
        template_file = step.get("点位图", "")
        action = step.get("动作", "")
        text_input = step.get("文本输入", "")
        wait_after = step.get("点击后等待", 0.5)
        screenshot_flag = str(step.get("截屏标志", "0"))
        scroll = step.get("滚屏", 0)
        select_point = step.get("选点", "中心点")
        on_fail = step.get("失败处理", "跳过")
        step_scope = str(step.get("截屏范围", default_scope))
        # 内容回读的结束哨兵：配置级默认，步骤可覆盖（空 = 不裁剪）
        clip_mark = str(step.get("文本裁剪至", config.get("文本裁剪至", "")) or "")
        clean_pats = step.get("清洗行") or config.get("清洗行") or []

        # 运行报告：先登记、后填充。这样即使本步「中止」直接 return，记录也不会丢。
        # 必须是每步一个新对象——复用同一个 dict 会让所有记录指向最后一次的值。
        if REC:
            REC["耗时"] = round(time.time() - REC.get("开始", time.time()), 2)
        REC = {"步骤": step_num, "描述": desc, "动作": action, "开始": time.time(),
               "结果": "通过", "原因": "", "置信度": None, "耗时": None}
        REPORT["步骤"].append(REC)

        # 4.0a 跳过条件：让「主通道 + 兜底通道」能在配置里表达而不用写分支代码。
        # 典型：豆包最新回复的复制按钮时有时无 —— 有就点按钮，没有（剪贴板仍空）才走拖选。
        skip_if = str(step.get("跳过条件", "") or "")
        if skip_if == "剪贴板够长":
            need = int(step.get("剪贴板阈值", 120))
            cur = (pyperclip.paste() or "").strip()
            if len(cur) >= need:
                print(f"\n步骤 {step_num}: {desc}")
                print(f"  [跳过] 跳过条件「剪贴板够长」成立（已有 {len(cur)} ≥ {need} 字符），不做任何操作")
                if REC:
                    REC["结果"] = "跳过"
                    REC["原因"] = f"剪贴板已有 {len(cur)} 字符"
                    REC["耗时"] = 0.0
                continue
        elif skip_if:
            print(f"  [警告] 未知跳过条件「{skip_if}」，已忽略")

        # 每步都重取一帧：控件位置会随内容行数/滚动变化，复用上一帧的坐标必然错位
        screenshot_path, shot_origin = shot(step_scope)

        print(f"\n步骤 {step_num}: {desc}")
        print(f"  截屏范围: {step_scope}")
        print(f"  点位图:   {template_file if template_file else '(空，跳过匹配)'}")
        print(f"  选点:     {select_point if select_point else '中心点(默认)'}")
        print(f"  动作:     {action}")
        print(f"  文本输入: {text_input if text_input else '(无)'}")
        print(f"  截屏标志: {screenshot_flag}")
        print(f"  滚屏:     {scroll if scroll else '(无)'}")
        print(f"  失败处理: {on_fail}")

        # 4.0 必要点位：前置门控，等待指定元素出现后再继续
        required_point = step.get("必要点位", None)
        if required_point:
            if not isinstance(required_point, list) or len(required_point) < 1:
                print(f"  [错误] 必要点位配置格式不正确: {required_point}")
                print("\n" + "=" * 50)
                print("工作流因必要点位配置错误而终止！")
                success = False
                return success

            req_template = required_point[0]
            req_max_retry = required_point[1] if len(required_point) > 1 else 1
            # 第 3 元素 = 每轮间隔秒；默认 10 沿用旧行为（旧流程依赖长等待给页面渲染）
            req_interval = float(required_point[2]) if len(required_point) > 2 else 10
            req_template_path = os.path.join(process_dir, req_template)

            print(f"  必要点位: 模板={req_template}, 最大重试={req_max_retry}, 间隔={req_interval}s")

            if not os.path.exists(req_template_path):
                print(f"  [错误] 必要点位模板文件不存在: {req_template_path}")
                print("\n" + "=" * 50)
                print("工作流因必要点位模板缺失而终止！")
                success = False
                return success

            req_count = 0
            req_matched = False
            scroll_dead = 0        # 「滚动再回」连续无效次数（帧差判不出位移）
            # 补救：每轮未命中就扰动一次（切换窗口状态 / 滚动再回），再判下一次。
            # 这是「元素没渲染，不是没到」这类问题唯一能配置化的解法：
            # 干等只会等到超时，必须主动触发界面重排。
            remedy_list = step.get("补救动作") or []
            if isinstance(remedy_list, str):
                remedy_list = [remedy_list]
            remedy_wait = float(step.get("补救等待", 0.8))
            if remedy_list:
                print(f"  补救动作: {remedy_list}（每轮未命中执行一次，间隔 {remedy_wait}s）")

            # 选取规则必须在门控阶段就生效：否则「门控通过 → 定位时发现没有合格候选」
            # 会直接猝死，补救动作永远不会被触发（RT-DB r2 就是这样取到用户消息的）。
            req_rules = step.get("选取规则") or []
            if isinstance(req_rules, str):
                req_rules = [req_rules]
            if req_rules:
                print(f"  选取规则: {req_rules}（门控与定位同时生效）")
            while True:
                print(f"  [必要点位] 第 {req_count + 1} 次判断，等待 {req_interval} 秒...")
                time.sleep(req_interval)

                # 重新截屏刷新画面
                screenshot_path, shot_origin = shot(step_scope)

                # 匹配必要点位
                req_results = find_text(screenshot_path, req_template_path, threshold=0.8)
                if req_results and req_rules:
                    req_results = apply_pick_rules(req_results, req_rules,
                                                   load_gray(screenshot_path), hwnd)
                if req_results:
                    if REC: REC["置信度"] = round(float(req_results[0]['置信度']), 4)
                    print(f"  [必要点位] 匹配成功! 置信度 {req_results[0]['置信度']:.4f}, 继续执行本步骤")
                    req_matched = True
                    break

                req_count += 1
                print(f"  [必要点位] 未匹配, 已重试 {req_count}/{req_max_retry}")

                if req_count > req_max_retry:
                    print(f"  [必要点位] 重试次数超限({req_count} > {req_max_retry}), 终止脚本")
                    print("\n" + "=" * 50)
                    print("工作流因必要点位未出现而终止！")
                    success = False
                    return success

                if remedy_list:
                    kind = remedy_list[(req_count - 1) % len(remedy_list)]
                    print(f"  [必要点位] 触发补救：{kind}")
                    eff = apply_remedy(kind, hwnd, process_name, step)
                    if eff is False:
                        # 不额外中止：轮次上限统一由 req_max_retry 管，多一个中止条件
                        # 会让「跑几轮才停」变得不可预测。但必须让它在报告里可见 ——
                        # 无声的空转补救比没有补救更有害（ensure_maximized 那次教训）。
                        scroll_dead += 1
                        if scroll_dead >= 2:
                            print("  [滚动无效果] 连续 2 次未检测到画面位移："
                                  "「滚动点位」可能落在侧栏/输入框，补救链基本空转")
                            REC.setdefault("警告", []).append("滚动点位无效")
                    else:
                        scroll_dead = 0
                    time.sleep(remedy_wait)

            if not req_matched:
                success = False
                return success

        # 4.0b 消失点位：反向门控——等指定元素「消失」后才继续
        # 适用于「完成信号只能靠"某提示消失"来表达」的场景：
        # 如封面缩略图生成中的「生成中」消失 = 上传与封面处理真正完成。
        # 与必要点位方向相反，但同样是内容判据，不依赖坐标。
        vanish_point = step.get("消失点位", None)
        if vanish_point:
            if not isinstance(vanish_point, list) or len(vanish_point) < 1:
                print(f"  [错误] 消失点位配置格式不正确: {vanish_point}")
                print("\n" + "=" * 50)
                print("工作流因消失点位配置错误而终止！")
                success = False
                return success

            va_template = vanish_point[0]
            va_max_retry = vanish_point[1] if len(vanish_point) > 1 else 5
            va_interval = vanish_point[2] if len(vanish_point) > 2 else 3
            va_template_path = os.path.join(process_dir, va_template)

            print(f"  消失点位: 模板={va_template}, 最大重试={va_max_retry}, 间隔={va_interval}s")

            if not os.path.exists(va_template_path):
                print(f"  [错误] 消失点位模板文件不存在: {va_template_path}")
                print("\n" + "=" * 50)
                print("工作流因消失点位模板缺失而终止！")
                success = False
                return success

            va_count = 0
            va_start = time.time()
            while True:
                # 每次检测都重新截屏，保证看到的是最新画面
                screenshot_path, shot_origin = shot(step_scope)
                va_results = find_text(screenshot_path, va_template_path, threshold=0.8)

                if not va_results:
                    print(f"  [消失点位] 已消失（第 {va_count + 1} 次检测，"
                          f"耗时 {time.time() - va_start:.1f}s），继续执行本步骤")
                    break

                va_count += 1
                print(f"  [消失点位] 仍存在（置信度 {va_results[0]['置信度']:.4f}），"
                      f"已等待 {va_count}/{va_max_retry}")

                if va_count > va_max_retry:
                    print(f"  [消失点位] 重试次数超限({va_count} > {va_max_retry}), 终止脚本")
                    print("\n" + "=" * 50)
                    print("工作流因消失点位未消失而终止！")
                    success = False
                    return success

                time.sleep(va_interval)

        # 4.0c 必要文本：内容门控——等焦点控件的文本达到长度且连续两次一致后才继续
        # 适用场景：「完成」没有稳定视觉信号（生成式输出逐字符回流），只能用内容判据。
        # 参数 [最短字符数, 最大重试, 间隔秒]，默认 [1, 10, 2]。
        need_text = step.get("必要文本", None)
        if need_text:
            if not isinstance(need_text, list) or len(need_text) < 1:
                print(f"  [错误] 必要文本配置格式不正确: {need_text}")
                print("\n" + "=" * 50)
                print("工作流因必要文本配置错误而终止！")
                success = False
                return success

            nt_min = int(need_text[0])
            nt_max_retry = int(need_text[1]) if len(need_text) > 1 else 10
            nt_interval = float(need_text[2]) if len(need_text) > 2 else 2
            print(f"  必要文本: 最短 {nt_min} 字符, 最大重试 {nt_max_retry}, 间隔 {nt_interval}s")

            nt_count = 0
            nt_prev = None
            nt_start = time.time()
            while True:
                time.sleep(nt_interval)
                cur = clip_text(read_clipboard_all(), clip_mark).strip()
                stable = nt_prev is not None and cur == nt_prev
                print(f"  [必要文本] 第 {nt_count + 1} 次: {len(cur)} 字符, 稳定={stable}"
                      f"（已等 {time.time() - nt_start:.1f}s）")
                if len(cur) >= nt_min and stable:
                    print(f"  [必要文本] 已满足，耗时 {time.time() - nt_start:.1f}s")
                    break
                nt_prev = cur
                nt_count += 1
                if nt_count > nt_max_retry:
                    print(f"  [必要文本] 重试次数超限({nt_count} > {nt_max_retry}), 终止脚本")
                    print("\n" + "=" * 50)
                    print("工作流因必要文本未满足而终止！")
                    success = False
                    return success

        # 4.0d 稳定点位：位置门控——等某模板的**全部候选位置**连续 N 次不变
        # 适用场景：生成式回答没有独立完成信号，但「内容还在长 → 消息列表就在滚动」
        # → 列表停止滚动即回答结束。2026-11-29 Talk-DB 实测：复制图标候选的 y 序列
        # 在生成期间持续漂移（470→428→400→344），结束后 16s 内完全不变。
        # 参数 [模板, 连续次数, 间隔秒]，另配「稳定超时」默认 40s、「稳定最少候选」默认 1。
        stable_pt = step.get("稳定点位", None)
        if stable_pt:
            if not isinstance(stable_pt, list) or len(stable_pt) < 1:
                print(f"  [错误] 稳定点位配置格式不正确: {stable_pt}")
                print("\n" + "=" * 50)
                success = False
                return success

            sp_template = stable_pt[0]
            sp_need = int(stable_pt[1]) if len(stable_pt) > 1 else 3
            sp_interval = float(stable_pt[2]) if len(stable_pt) > 2 else 0.5
            sp_timeout = float(step.get("稳定超时", 40))
            sp_mincand = int(step.get("稳定最少候选", 1))
            sp_path = os.path.join(process_dir, sp_template)

            print(f"  稳定点位: 模板={sp_template}, 需连续 {sp_need} 次不变, 间隔={sp_interval}s, 超时={sp_timeout}s")
            if not os.path.exists(sp_path):
                print(f"  [错误] 稳定点位模板文件不存在: {sp_path}")
                print("\n" + "=" * 50)
                success = False
                return success

            sp_prev = None
            sp_same = 0
            sp_start = time.time()
            sp_ok = False
            while True:
                screenshot_path, shot_origin = shot(step_scope)
                sp_res = find_text(screenshot_path, sp_path, threshold=0.8)
                sp_sig = tuple(sorted(r["中心点"][1] for r in sp_res))
                if len(sp_sig) >= sp_mincand and sp_prev is not None and sp_sig == sp_prev:
                    sp_same += 1
                else:
                    sp_same = 0
                print(f"  [稳定点位] 候选 {len(sp_sig)} 个 y={list(sp_sig)} "
                      f"稳定 {sp_same}/{sp_need}（已等 {time.time() - sp_start:.1f}s）")
                if sp_same >= sp_need:
                    print(f"  [稳定点位] 位置已稳定，耗时 {time.time() - sp_start:.1f}s")
                    sp_ok = True
                    break
                if time.time() - sp_start > sp_timeout:
                    break
                sp_prev = sp_sig
                time.sleep(sp_interval)

            if not sp_ok:
                msg = f"稳定点位 {sp_timeout}s 内未稳定"
                print(f"  [稳定点位] {msg}")
                if step_fail(msg, on_fail):
                    print("\n" + "=" * 50)
                    print("工作流因稳定点位未就绪而终止！")
                    success = False
                    return success

        cx, cy = None, None

        # 4.1 如果点位图不为空，执行模板匹配
        if template_file:
            template_path = os.path.join(process_dir, template_file)
            if not os.path.exists(template_path):
                # 统一走 step_fail：失败原因要进运行报告，不能只打印在屏幕上
                if step_fail(f"点位图文件不存在: {template_path}", on_fail):
                    print("\n" + "=" * 50)
                    print("工作流因步骤失败而终止！")
                    success = False
                    return success
                continue

            print(f"  正在匹配点位...")
            results = find_text(screenshot_path, template_path, threshold=0.8)

            # 4.1-0 选取规则：按邻域特征剔除「属于别人」的同款元素。
            # 与 4.1a 候选筛选的区别是层次不同：候选筛选只会「在候选里挑一个」，
            # 挑不到对的就只能挑个没那么错的；选取规则允许「一个都不合格」，
            # 从而把选错变成显式失败（宁可中止，不产出假成功）。
            pick_rules = step.get("选取规则") or []
            if isinstance(pick_rules, str):
                pick_rules = [pick_rules]
            if results and pick_rules:
                results = apply_pick_rules(results, pick_rules, load_gray(screenshot_path), hwnd)
                if not results:
                    if step_fail(f"选取规则过滤后无合格候选（规则={pick_rules}）", on_fail):
                        print("\n" + "=" * 50)
                        print("工作流因无合格候选而终止！")
                        success = False
                        return success
                    continue

            if not results:
                if step_fail("未找到匹配的点位", on_fail):
                    print("\n" + "=" * 50)
                    print("工作流因步骤失败而终止！")
                    success = False
                    return success
                continue

            best = results[0]

            # 4.1a 候选筛选：同一模板常在多处命中（如「每条消息各有一个复制图标」），
            # 默认取置信度最高者；需要按位置挑选时必须显式声明，而不是裁图限定区域——
            # 裁图等于把坐标写进流程，同日要「零坐标」原则冲突，换个分辨率就失效。
            pick = step.get("候选筛选", None)
            if pick and isinstance(pick, list):
                def _pick_key(m):
                    x, y = m["中心点"]
                    out = []
                    for rule in pick:
                        axis, order = rule[0], rule[1]
                        val = x if axis == "x" else y
                        out.append(val if order == "+" else -val)
                    return tuple(out)

                before = len(results)
                results = sorted(results, key=_pick_key)
                print(f"  [候选筛选] {before} 个候选，按 {pick} 排序 → 选中 中心点{results[0]['中心点']}"
                      f"（置信度 {results[0]['置信度']:.4f}）")
                best = results[0]

            cx, cy = resolve_point(best, select_point)
            if REC: REC["置信度"] = round(float(best['置信度']), 4)
            print(f"  匹配成功: 左上角{best['左上角']}, 尺寸{best['尺寸']}, 置信度 {best['置信度']:.4f}")
            # 模板匹配坐标基于「截图坐标系」，加上截图原点换算为屏幕绝对坐标
            # （窗口范围时原点可能为负值；屏幕范围时原点为 (0,0)）
            cx, cy = cx + shot_origin[0], cy + shot_origin[1]
            print(f"  选点结果(屏幕): ({cx}, {cy})")

            # 移动鼠标到点位
            print(f"  移动鼠标到: ({cx}, {cy})")
            pyautogui.moveTo(cx, cy)
            time.sleep(0.2)
        else:
            print(f"  点位图为空，跳过点位查找")

        # 4.1b 聚焦点位：文本类动作前先把焦点落到输入框内
        # 为什么需要：焦点位置决定 Ctrl+A 的作用域，三档都会「静默成功」——
        #   焦点在输入框内 → 只选正文；焦点在框内按钮上 → 选整个编辑器容器（含页脚文案、按钮标签）；
        #   焦点在页面层 → 选整页（实测 4342 字符）。
        # 先把光标点进输入框范围一次，作用域就收敛到正文，复制/删除才有意义。
        # 支持多候选（数组）：按序尝试，命中即用。优先放「框内即可点击的锚点」（如占位文字，
        # 框为空时才可见），取不到再退回「能把焦点交还输入框的导航项」。
        focus_tpl = step.get("聚焦点位", "")
        focus_list = [focus_tpl] if isinstance(focus_tpl, str) and focus_tpl else \
            ([str(x) for x in focus_tpl if str(x)] if isinstance(focus_tpl, list) else [])
        focused = False
        for idx, tpl in enumerate(focus_list):
            focus_path = os.path.join(process_dir, tpl)
            if not os.path.exists(focus_path):
                print(f"  [聚焦] 候选 {idx + 1}/{len(focus_list)} 模板不存在: {tpl}")
                continue
            fres = find_text(screenshot_path, focus_path, threshold=0.8)
            if not fres:
                print(f"  [聚焦] 候选 {idx + 1}/{len(focus_list)} 未命中: {tpl}")
                continue
            fx, fy = fres[0]["中心点"]
            fx, fy = fx + shot_origin[0], fy + shot_origin[1]
            if REC: REC.setdefault("置信度", round(float(fres[0]['置信度']), 4))
            print(f"  聚焦: 单击 {tpl} ({fx}, {fy}) 置信度 {fres[0]['置信度']:.4f}")
            pyautogui.click(fx, fy)
            time.sleep(float(step.get("聚焦后等待", 0.6)))
            screenshot_path, shot_origin = shot(step_scope)
            focused = True
            break
        if focus_list and not focused:
            # 聚焦可选：用于「有空框就点进去、非空就靠后续重试」的场景。
            # 框非空时占位文字消失，此时框内不存在任何稳定可见的锚点（实测点「+」会把焦点甩到页面层，
            # 点模型 chip 区域与点正文一样都是"碰运气落在文本上"），只能退化为回读重试。
            if step.get("聚焦可选"):
                print(f"  [聚焦] 全部候选未命中，按「聚集可选」跳过（继续执行本步动作）: {focus_list}")
            elif step_fail(f"聚焦点位全部候选未命中: {focus_list}", on_fail):
                print("\n" + "=" * 50)
                return False
            else:
                continue

        # 4.2 执行动作
        if action == "确保前台":
            # 任务栏按钮是 toggle：目标已在前台时点它 = 最小化。故先判状态，已在前台则不动手。
            proc = str(step.get("目标进程", process_name))
            if is_foreground(proc):
                print(f"  [跳过] 已在 {proc} 前台，不点击（避免 toggle 最小化）")
            elif cx is None:
                if step_fail("未定位到唤起点位，无法切前台", "中止"):
                    print("\n" + "=" * 50)
                    return False
                continue
            else:
                print(f"  执行单击(唤起): ({cx}, {cy})")
                pyautogui.click(cx, cy)
                time.sleep(wait_after)
            ok = is_foreground(proc)
            print(f"  断言「前台进程为 {proc}」→ {'通过' if ok else '不通过'}")
            if not ok:
                if step_fail("前台断言不通过", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
        elif action == "复制":
            # 内容判据的唯一来源：把焦点控件里的文本取出来，落盘供后续步骤与人工核对
            txt = clean_lines(clip_text(read_clipboard_all(), clip_mark).strip(), clean_pats)
            min_len = int(step.get("最短长度", 1))
            print(f"  复制到 {len(txt)} 字符（要求 ≥{min_len}）")
            if len(txt) < min_len:
                if step_fail(f"剪贴板内容过短（{len(txt)} < {min_len}）", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            out_name = str(step.get("复制落盘", "") or "")
            if out_name:
                out_path = os.path.join(process_dir, out_name)
                with open(out_path, "w", encoding="utf-8") as f:
                    f.write(txt)
                print(f"  已落盘: {out_path}")
            for line in txt.splitlines():
                print(f"    | {line}")
        elif action == "保存剪贴板":
            # 用于「点界面上的复制按钮、再取剪贴板」的流程（如豆包消息下方的复制图标）。
            # 不能复用「复制」动作：那个走 Ctrl+A/C，会用页面选区覆盖刚拿到的内容。
            txt = clean_lines(pyperclip.paste(), clean_pats)
            min_len = int(step.get("最短长度", 1))
            print(f"  剪贴板 {len(txt)} 字符（要求 ≥{min_len}）")
            if len(txt.strip()) < min_len:
                if step_fail(f"剪贴板内容过短（{len(txt.strip())} < {min_len}）", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            # 串味检测（v2.2.0）：多段搬运共用一块剪贴板时，「长度够」不等于「内容对」——
            # 复制没生效时剪贴板里还留着上一段的干净文本，长度断言会一路绿灯。
            # 这里把它变成显式失败：宁可中止，也不产出「看起来成功」的错误内容。
            # v2.4.2：支持通配符。循环外的收尾步骤拿不到总轮数 N，只能列举 r1..rN，
            # 一旦漏项就是静默失效（取到旧内容却检测不到、报告全绿）；改成
            # run/rt_db_r*.txt 一次覆盖，N 多少都成立。
            forb = step.get("剪贴板不得等于") or []
            if isinstance(forb, str):
                forb = [forb]
            # 自身落盘路径必须排除：rt_db_*.txt 会匹配到 rt_db_final.txt 自己，
            # 第二次运行时剪贴板内容与上次留下的 final 相同 → 自己把自己判失败。
            _self_name = str(step.get("剪贴板落盘", "") or "clip.txt")
            self_path = os.path.normcase(os.path.abspath(
                _self_name if os.path.isabs(_self_name)
                else os.path.join(process_dir, _self_name)))
            targets, n_glob = [], 0
            for fp in forb:
                raw = str(fp)
                full = raw if os.path.isabs(raw) else os.path.join(process_dir, raw)
                if any(ch in raw for ch in "*?["):
                    n_glob += 1
                    targets.extend(h for h in glob.glob(full)
                                   if os.path.normcase(os.path.abspath(h)) != self_path)
                else:
                    targets.append(full)
            # 去重保序：同一文件可能被多条 pattern 同时命中
            seen, uniq = set(), []
            for p in targets:
                k = os.path.normcase(os.path.abspath(p))
                if k not in seen:
                    seen.add(k)
                    uniq.append(p)
            if n_glob:
                print(f"  串味比对: {n_glob} 条通配符展开为 {len(uniq)} 个文件")
            same_as = None
            for p in uniq:
                if not os.path.exists(p):
                    continue
                try:
                    with open(p, encoding="utf-8") as f:
                        other = f.read()
                except Exception:
                    continue
                if norm_text(other) and norm_text(other) == norm_text(txt):
                    try:
                        same_as = os.path.relpath(p, process_dir).replace("\\", "/")
                    except ValueError:
                        same_as = p
                    break
            if same_as:
                if step_fail(f"剪贴板内容与 {same_as} 相同（疑似取到上一条）", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            out_name = str(step.get("剪贴板落盘", "") or "clip.txt")
            out_path = os.path.join(process_dir, out_name)
            with open(out_path, "w", encoding="utf-8") as f:
                f.write(txt)
            print(f"  已落盘: {out_path}")
            for line in txt.splitlines():
                print(f"    | {line}")
        elif action == "清空剪贴板":
            # 防跨轮污染：上一轮的产物会留在剪贴板里，让「跳过条件=剪贴板够长」误判
            pyperclip.copy("")
            time.sleep(0.2)
            print(f"  剪贴板已清空（当前 {len(pyperclip.paste())} 字符）")
        elif action == "清空输入框":
            # 副作用清理：必须自证清空，否则下一步的占位定位必然失败
            pyautogui.hotkey("ctrl", "a")
            time.sleep(0.15)
            pyautogui.press("delete")
            time.sleep(wait_after)
            left = clip_text(read_clipboard_all(), clip_mark).strip()
            print(f"  清空后回读 {len(left)} 字符（已按哨兵裁剪）")
            if left.strip():
                if step_fail(f"输入框未清空，残留 {len(left)} 字符", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
        elif action == "粘贴文本":
            # 文本来自落盘文件而不是配置字面量：这类流程的产物是生成式文本，无法预先写进配置
            src_name = str(step.get("文本来源", "") or "")
            src_path = os.path.join(process_dir, src_name) if src_name else ""
            if not src_path or not os.path.exists(src_path):
                if step_fail(f"文本来源文件不存在: {src_path}", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            with open(src_path, encoding="utf-8") as f:
                body = f.read().strip()
            # 前缀/后缀：可选、**不 strip**。空白即语义，用户写的换行必须逐字符原样保留。
            # 段间不插任何字符（机械拼接）——分隔完全由文件里的换行承载。
            segs, bad = [], None
            for key, label in (("前缀文本路径", "前缀"), ("后缀文本路径", "后缀")):
                name = str(step.get(key, "") or "").strip()
                if not name:
                    segs.append("")        # 未配置或空串：一律视为未配置
                    continue
                p = os.path.join(process_dir, name)
                if not os.path.exists(p):
                    bad = f"{label}文本文件不存在: {p}"
                    break
                with open(p, encoding="utf-8") as fh:
                    segs.append(fh.read())
            if bad:
                if step_fail(bad, on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            pre_txt, post_txt = segs
            txt = pre_txt + body + post_txt
            if not txt.strip():
                # 空内容粘贴必然「粘了个寂寞」，且回读 got=="" 会误判通过
                if step_fail("拼接结果为空（正文与前后缀均无有效内容）", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            if pre_txt or post_txt:
                print(f"  分段: 前缀 {len(pre_txt)} + 正文 {len(body)} + "
                      f"后缀 {len(post_txt)} = {len(txt)} 字符")
                preview = os.path.join(process_dir, "run", "paste_preview.txt")
                try:
                    os.makedirs(os.path.dirname(preview), exist_ok=True)
                    with open(preview, "w", encoding="utf-8") as fh:
                        fh.write(txt)
                    print(f"  拼接预览: {preview}")
                except OSError as e:
                    print(f"  [警告] 预览落盘失败（不影响粘贴）: {e}")
            print(f"  读取 {len(txt)} 字符: {src_path}")
            if cx is not None:
                pyautogui.click(cx, cy)
                time.sleep(0.35)
            pre_wait = float(step.get("粘贴前等待", 0))
            if pre_wait:
                # 切页后编辑器会重新挂载并回填草稿，此时粘贴会被覆盖掉。
                # B 形态没有「页面就绪」门控，只能靠固定等待 + 多次重试兜底。
                print(f"  等待编辑器就绪 {pre_wait}s...")
                time.sleep(pre_wait)
            retry = max(1, int(step.get("粘贴重试", 1)))
            same = False
            got = ""
            # v2.4.1：回读侧本就 .strip()，若前后缀带端部换行（记事本保存必补 \n），
            # 严格比较 got == txt 会必失败。改为对 txt 也只比 strip 后的值；
            # 只影响「校验」，实际写进剪贴板的仍是 txt 原文。
            txt_cmp = txt.strip()
            for attempt in range(1, retry + 1):
                pyperclip.copy(txt)
                time.sleep(0.25)
                pyautogui.hotkey("ctrl", "a")
                time.sleep(0.1)
                pyautogui.hotkey("ctrl", "v")
                time.sleep(wait_after)
                got = clip_text(read_clipboard_all(), clip_mark).strip()
                same = got == txt_cmp
                print(f"  第 {attempt}/{retry} 次粘贴：回读 {len(got)} 字符｜"
                      f"断言「等于来源文本」→ {'通过' if same else '不通过'}")
                if same:
                    break
                time.sleep(1.2)
            if not same:
                if step_fail("粘贴回读不一致（重试已用尽）", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
        elif action == "单击" and cx is not None:
            print(f"  执行单击: ({cx}, {cy})")
            pyautogui.click(cx, cy)
            time.sleep(wait_after)
            print(f"  单击完成，等待 {wait_after}s")

            # 点击后校验剪贴板（v2.3.1）：界面的「复制」按钮写剪贴板是**异步**的，
            # 实测 5 次里有 3 次要第 2–3 次点击才写进去，而点击本身没有失败反馈。
            # 没有这一层，「点到了但剪贴板是空的」只能等下一步的「剪贴板过短」去发现，
            # 那时已经失去重试的机会。
            vmin = int(step.get("点击后校验剪贴板", 0) or 0)
            if vmin > 0:
                tries = max(1, int(step.get("点击重试", 1) or 1))
                for k in range(tries):
                    got = len(pyperclip.paste().strip())
                    if got >= vmin:
                        print(f"  [点击校验] 剪贴板 {got} 字符（≥{vmin}），第 {k + 1} 次点击生效")
                        break
                    if k + 1 >= tries:
                        print(f"  [点击校验] {tries} 次点击后剪贴板仍为 {got} 字符（<{vmin}）")
                        break
                    print(f"  [点击校验] 剪贴板 {got} 字符（<{vmin}）→ 重试点击 {k + 2}/{tries}")
                    pyautogui.moveTo(cx, cy)
                    time.sleep(0.3)
                    pyautogui.click(cx, cy)
                    time.sleep(max(wait_after, 1.0))
        elif action == "拖选":
            # 拖选：起点/终点各由「模板 + 偏移」给出。
            # 为什么不用绝对坐标：换分辨率即失效；锚在模板上仍能跟随布局漂移。
            # 典型用途：目标控件不提供「复制」按钮时（豆包最新 AI 回复），只能框选文本再 Ctrl+C。
            def _drag_point(tpl_key, off_key, fallback):
                tpl = str(step.get(tpl_key, "") or "")
                off = step.get(off_key) or [0, 0]
                if not isinstance(off, (list, tuple)) or len(off) != 2:
                    off = [0, 0]
                if not tpl:
                    if fallback is None:
                        return None
                    return (float(fallback[0]) + float(off[0]), float(fallback[1]) + float(off[1]))
                tp = tpl if os.path.isabs(tpl) else os.path.join(process_dir, tpl)
                if not os.path.exists(tp):
                    print(f"  [拖选] 锚点模板不存在: {tp}")
                    return None
                rr = find_text(screenshot_path, tp, threshold=0.8)
                if not rr:
                    print(f"  [拖选] 锚点未命中: {tpl}")
                    return None
                bx, by = rr[0]["中心点"]
                if REC and REC.get("置信度") is None:
                    REC["置信度"] = round(float(rr[0]["置信度"]), 4)
                return (float(shot_origin[0] + bx + float(off[0])),
                        float(shot_origin[1] + by + float(off[1])))

            p0 = _drag_point("起点点位图", "起点偏移", (cx, cy) if cx is not None else None)
            p1 = _drag_point("终点点位图", "终点偏移", None)
            if not p0 or not p1:
                if step_fail("拖选起点或终点无法定位", on_fail):
                    print("\n" + "=" * 50)
                    return False
                continue
            print(f"  拖选: ({p0[0]:.0f},{p0[1]:.0f}) → ({p1[0]:.0f},{p1[1]:.0f})")
            pyautogui.moveTo(p0[0], p0[1])
            time.sleep(0.3)
            pyautogui.mouseDown()
            time.sleep(0.12)
            pyautogui.moveTo((p0[0] + p1[0]) / 2, (p0[1] + p1[1]) / 2, duration=0.32)
            pyautogui.moveTo(p1[0], p1[1], duration=0.42)
            time.sleep(0.12)
            pyautogui.mouseUp()
            time.sleep(wait_after)

            # 拖选后立刻 Ctrl+C：选区一旦被别的点击打断就没了，不能留到下一步。
            # 不能走「复制」动作（它会先 Ctrl+A，把整页选中，覆盖刚做的选区）。
            if str(step.get("拖选后复制", "")) in ("1", "true", "True"):
                pyperclip.copy("")
                pyautogui.hotkey("ctrl", "c")
                time.sleep(0.7)
                got = clean_lines(pyperclip.paste(), clean_pats)
                print(f"  拖选后复制 {len(got)} 字符")
                min_len = int(step.get("最短长度", 1))
                if len(got.strip()) < min_len:
                    if step_fail(f"拖选后剪贴板过短（{len(got.strip())} < {min_len}）", on_fail):
                        print("\n" + "=" * 50)
                        return False
                    continue
                out_name = str(step.get("剪贴板落盘", "") or "")
                if out_name:
                    out_path = os.path.join(process_dir, out_name)
                    with open(out_path, "w", encoding="utf-8") as f:
                        f.write(got)
                    print(f"  已落盘: {out_path}")
                print(f"  首 40 字符: {got.strip()[:40]!r}")
        elif action == "切换窗口状态":
            # 显式扰动（v2.2.1）：豆包「最新 AI 回复」的操作栏经常不渲染，
            # 而它不渲染时，同一模板会命中**用户消息**的操作栏（在右侧），
            # 于是「等到了图标」照样成立、复制出来却是上一层的内容。
            # 把扰动做成独立动作，就能在「取回复」之前强制重排一次，而不必等门控失败。
            print("  执行窗口状态切换（最大化 ↔ 还原）")
            toggle_window_state(hwnd, process_name)
            time.sleep(wait_after)
            print(f"  切换完成，等待 {wait_after}s")
        elif action == "确保窗口状态":
            # 带目标状态的扰动（v2.3.0）：切完必须校验回到目标态。
            # 裸切换可能停在还原态，而还原态下窗口宽度变化会让所有相对量判据失真
            # （如「横带左」的相对 x），后续步骤会静默偏掉。
            target = str(step.get("窗口状态", "最大化"))
            print(f"  确保窗口状态 = {target}")
            if target == "最大化":
                if not ensure_maximized(hwnd, process_name):
                    if step_fail("窗口未能切换到最大化（已重试 3 轮）", on_fail):
                        print("\n" + "=" * 50)
                        print("工作流因窗口状态未达成而终止！")
                        success = False
                        return success
                    continue
            else:
                print(f"  [警告] 未实现的窗口状态: {target}")
            time.sleep(wait_after)
            print(f"  状态校验通过，等待 {wait_after}s")
        elif action == "回车":
            print(f"  执行回车")
            pyautogui.press('enter')
            time.sleep(wait_after)
            print(f"  回车完成，等待 {wait_after}s")
        elif action == "按键":
            # 用控件访问键聚焦目标，不依赖任何坐标：如「文件名(N):」→ alt+n
            keys = str(step.get("按键", "")).strip()
            parts = [k.strip() for k in keys.split("+") if k.strip()]
            if not parts:
                print(f"  [错误] 动作为「按键」但未配置「按键」字段")
            else:
                print(f"  执行按键: {keys}")
                pyautogui.hotkey(*parts)
                time.sleep(wait_after)
                print(f"  按键完成，等待 {wait_after}s")
        elif action and cx is None:
            print(f"  [跳过] 无坐标，无法执行动作: {action}")

        # 4.3 如果文本输入不为空，输入文本（通过剪贴板粘贴支持中文）
        if text_input:
            print(f"  输入文本: {text_input}")
            pyperclip.copy(text_input)
            # 先全选再粘贴：避免重复运行时与输入框残留内容叠加（如上次遗留的文件路径）
            pyautogui.hotkey('ctrl', 'a')
            time.sleep(0.1)
            pyautogui.hotkey('ctrl', 'v')
            time.sleep(0.3)
            print(f"  文本输入完成")

        # 4.4 如果滚屏不为0，执行滚屏
        if scroll and scroll != 0:
            direction = "向上" if scroll > 0 else "向下"
            print(f"  执行滚屏: {direction} {abs(scroll)} 个半屏")
            # v2.4.3：此处原本忽略「点位图」算出的 cx,cy（只在点击/拖选分支用），
            # 所以滚屏步骤配点位图是纯装饰，滚哪由指针位置决定。改由「滚动点位」显式指定。
            scroll_screen(scroll, hwnd, resolve_scroll_point(step, hwnd))
            time.sleep(0.5)
            print(f"  滚屏完成")

        # 4.5 如果截屏标志为1，截屏覆盖当前范围的帧
        if screenshot_flag == "1":
            print(f"  截屏标志为1，正在截屏覆盖: {screenshot_path}")
            screenshot_path, shot_origin = shot(step_scope)
            print(f"  截屏已更新")

    if REC:
        REC["耗时"] = round(time.time() - REC.get("开始", time.time()), 2)
    REPORT["结果"] = "完成" if success else "中止"
    REPORT["耗时"] = round(sum((s.get("耗时") or 0) for s in REPORT["步骤"]), 2)
    print("\n" + "=" * 50)
    print("工作流执行完成！")
    return success


def check_config(config, config_path):
    """静态校验：只看配置与文件，不点鼠标、不切窗口、不截屏。

    返回 (errors, warns, stats)。errors 非空即不可跑（退出码 1）。
    这是公版引擎的第一道闸：字段拼写、模板缺失、门控参数形状、依赖缺失，
    都能在动手之前暴露，而不是跑到第 7 步才 "未找到匹配的点位"。
    """
    errors, warns = [], []
    stats = {"步骤": 0, "模板": 0, "门控": 0, "动作": 0}

    def err(step, msg):
        errors.append((step, msg))

    def warn(step, msg):
        warns.append((step, msg))

    # --- 顶层 ---
    for k in config:
        if k not in CONFIG_FIELDS:
            warn("-", f"未知配置字段「{k}」，引擎会忽略它")
    proc = str(config.get("进程名", "") or "")
    if not proc:
        err("-", "缺少「进程名」")
    elif proc.lower().endswith(".exe"):
        err("-", f"「进程名」不要带 .exe（当前 {proc}），窗口查找用的是进程名")

    wt = config.get("窗口终态")
    if wt is not None:
        if not isinstance(wt, dict):
            err("-", f"「窗口终态」必须是 {{进程名, 状态}} 对象，当前 {wt!r}")
        else:
            st = str(wt.get("状态", "") or "")
            if st not in ("最大化",):
                warn("-", f"「窗口终态」目前只实现 最大化，当前 {st!r}（不会生效）")
            wp = wt.get("进程名")
            if wp and str(wp).lower().endswith(".exe"):
                err("-", "「窗口终态.进程名」不要带 .exe")

    # 截止时间（v2.4.0）：格式错就报错而不是静默忽略——写错成 "25:00" 却以为
    # 设了防线，比没设更危险（会跑到天亮才发现没停）。
    dl = config.get("截止时间")
    if dl is not None:
        if parse_deadline(dl) is None:
            err("-", f"「截止时间」格式应为 HH:MM（24 小时制，00:00–23:59），当前 {dl!r}")
        else:
            # 注意：check_config 是在 expand_loops 之后调用的，此时「循环」键已被摊平，
            # 只剩 _循环 内部戳。两处都要认，否则真实配置会被误报「没有循环块」。
            has_loop = any(isinstance(x, dict) and ("循环" in x or x.get("_循环") is not None)
                           for x in (config.get("工作流") or []))
            if not has_loop:
                warn("-", "「截止时间」已配置但没有「循环」块，不会产生任何效果")
            elif now_minutes() >= parse_deadline(dl):
                warn("-", f"当前 {fmt_minutes(now_minutes())} 已晚于截止时间 "
                          f"{fmt_minutes(parse_deadline(dl))}，各循环块只会执行第 1 轮")

    workflow = config.get("工作流")
    if not isinstance(workflow, list) or not workflow:
        err("-", "「工作流」必须是非空数组")
        return errors, warns, stats
    stats["步骤"] = len(workflow)

    tpl_dir = resolve_template_dir(config, config_path) if config_path else os.path.join(SCRIPT_DIR, proc)
    if not os.path.isdir(tpl_dir):
        err("-", f"模板目录不存在: {tpl_dir}")

    seen = {}
    for i, step in enumerate(workflow):
        sn = str(step.get("步骤", f"#{i + 1}"))
        if sn in seen:
            err(sn, f"步骤号重复（与第 {seen[sn] + 1} 条冲突）")
        seen[sn] = i

        for k in step:
            if k.startswith("_"):
                # 引擎内部戳（_循环/_轮次），由 expand_loops 在展开时写入，
                # 不是用户可写字段，不参与拼写校验
                continue
            if k not in STEP_FIELDS:
                err(sn, f"未知字段「{k}」——拼写错误？引擎会忽略它，配置意图不会生效")

        action = str(step.get("动作", "") or "")
        if action not in ACTIONS:
            err(sn, f"未知动作「{action}」，可选: {[a for a in ACTIONS if a]}")
        elif action:
            stats["动作"] += 1

        on_fail = str(step.get("失败处理", "跳过"))
        if on_fail not in ("中止", "跳过"):
            err(sn, f"「失败处理」只能是 中止/跳过，当前「{on_fail}」")
        if action in ("粘贴文本", "复制", "清空输入框") and on_fail != "中止":
            warn(sn, f"动作「{action}」建议失败处理=中止（回读类动作失败后继续，会污染后续断言）")

        # --- 模板存在性 ---
        need = []
        if step.get("点位图"):
            need.append(("点位图", step["点位图"]))
        for name in step.get("聚焦点位") or []:
            need.append(("聚焦点位", name))
        for key in ("必要点位", "消失点位", "稳定点位"):
            v = step.get(key)
            if isinstance(v, list) and v:
                need.append((key, v[0]))
        for key, name in need:
            stats["模板"] += 1
            if not os.path.exists(os.path.join(tpl_dir, str(name))):
                err(sn, f"{key} 引用的模板不存在: {os.path.join(tpl_dir, str(name))}")

        # --- 门控参数形状 ---
        for key in ("必要点位", "消失点位", "稳定点位", "必要文本"):
            v = step.get(key)
            if v is None:
                continue
            stats["门控"] += 1
            if not isinstance(v, list) or not (1 <= len(v) <= 3):
                err(sn, f"「{key}」必须是 1–3 个元素的数组，当前 {v!r}")
                continue
            for x in v[1:]:
                if not isinstance(x, (int, float)):
                    err(sn, f"「{key}」除首元素外必须是数字，当前 {x!r}")
                elif x <= 0:
                    err(sn, f"「{key}」次数与间隔必须 > 0")
            if len(v) < 3:
                warn(sn, f"「{key}」只给了 {len(v)} 个元素，间隔将取默认值"
                          f"（必要点位 10s / 消失点位 3s / 稳定点位 0.5s / 必要文本 2s），确认是否有意")
        if step.get("稳定最少候选") is not None and not step.get("稳定点位"):
            warn(sn, "「稳定最少候选」只在「稳定点位」存在时生效，本步是空操作")
        if step.get("聚焦可选") and not step.get("聚焦点位"):
            warn(sn, "「聚焦可选」只在「聚焦点位」存在时生效")

        cs = step.get("候选筛选")
        if cs is not None:
            if not isinstance(cs, list) or not all(str(x) in ("x+", "x-", "y+", "y-") for x in cs):
                err(sn, f"「候选筛选」必须是 [x+/x-/y+/y-] 的子集，当前 {cs!r}")

        # 选取规则：邻域特征过滤，元素形如 左邻空白[:pad:gap:limit] / 横带左[:ratio] / 右邻图标>=[:n]
        pr = step.get("选取规则")
        if pr is not None:
            pr_list = [pr] if isinstance(pr, str) else pr
            if not isinstance(pr_list, list) or not pr_list:
                err(sn, f"「选取规则」必须是字符串或非空数组，当前 {pr!r}")
            else:
                known = ("左邻空白", "横带左", "右邻图标>=")
                for x in pr_list:
                    name = str(x).split(":")[0]
                    if name not in known:
                        err(sn, f"「选取规则」不支持 {name!r}，可用 {list(known)}")
                    elif ":" in str(x):
                        nums = str(x).split(":")[1:]
                        if not all(p.strip().lstrip("-").replace(".", "", 1).isdigit() for p in nums):
                            err(sn, f"「选取规则」参数必须是数字，当前 {x!r}")
                if step.get("候选筛选"):
                    warn(sn, "「选取规则」与「候选筛选」同时存在：先按规则过滤，再按位置排序（规则优先）")
                if not step.get("点位图") and not step.get("必要点位"):
                    warn(sn, "「选取规则」只在有「点位图」或「必要点位」的步骤上生效，本步是空操作")

        if step.get("窗口状态") is not None:
            if str(step.get("窗口状态")) not in ("最大化",):
                warn(sn, f"「窗口状态」目前只实现 最大化，当前 {step.get('窗口状态')!r}")
            if str(step.get("动作", "")) != "确保窗口状态":
                warn(sn, "「窗口状态」只在「动作=确保窗口状态」时生效，本步是空操作")

        if step.get("选点") and not isinstance(step["选点"], (str, dict)):
            err(sn, "「选点」必须是字符串或 {x,y} 对象")

        ra = step.get("补救动作")
        if ra is not None:
            ra_list = [ra] if isinstance(ra, str) else ra
            if not isinstance(ra_list, list) or not ra_list:
                err(sn, f"「补救动作」必须是字符串或非空数组，当前 {ra!r}")
            else:
                bad = [x for x in ra_list if str(x) not in REMEDIES]
                if bad:
                    err(sn, f"「补救动作」只支持 {list(REMEDIES)}，不认识 {bad}")
            if not step.get("必要点位"):
                warn(sn, "「补救动作」只在「必要点位」未命中时触发，本步没有必要点位，属于空操作")

        sp = step.get("滚动点位")
        if sp is not None and sp != "":
            if parse_scroll_point(sp) is None:
                err(sn, f"「滚动点位」需为 [x, y] 两个数（或等价的 \"x,y\" 字符串），当前 {sp!r}")
            else:
                ra2 = step.get("补救动作") or []
                ra2 = [ra2] if isinstance(ra2, str) else ra2
                if not step.get("滚屏") and "滚动再回" not in [str(x) for x in ra2]:
                    warn(sn, "「滚动点位」只对「滚屏」动作与「滚动再回」补救生效，本步两者都没有，属空操作")

        # --- 动作的前置依赖 ---
        if action == "粘贴文本":
            # v2.4.1：路径若来自 {r} 等占位符（展开后已变成具体文件名，故要看 _占位 戳），
            # 首次运行前必然不存在。报 error 会把「还没跑过的正确配置」挡在 --check 外，
            # 降级为 warning。
            placeholders = step.get("_占位") or []

            def _chk_text_file(key, label, required):
                v = step.get(key)
                if v is None or not str(v).strip():
                    if required:
                        err(sn, f"动作「粘贴文本」缺「{key}」")
                    return
                full = os.path.join(tpl_dir, str(v))
                if os.path.exists(full):
                    return
                if "{" in str(v) or key in placeholders:
                    warn(sn, f"「{key}」含占位符，路径尚不存在（运行期生成）: {full}")
                else:
                    err(sn, f"{label}文件不存在: {full}")

            _chk_text_file("文本来源", "「文本来源」", True)
            _chk_text_file("前缀文本路径", "「前缀文本路径」", False)
            _chk_text_file("后缀文本路径", "「后缀文本路径」", False)
        if action == "按键" and not step.get("按键"):
            err(sn, "动作「按键」缺「按键」键名")
        for key in ("剪贴板落盘", "复制落盘"):
            if step.get(key):
                parent = os.path.dirname(os.path.join(tpl_dir, str(step[key])))
                if parent and not os.path.isdir(parent):
                    err(sn, f"「{key}」的上级目录不存在: {parent}")
        if step.get("最短长度") is not None and not isinstance(step["最短长度"], int):
            err(sn, "「最短长度」必须是整数")
        if step.get("剪贴板不得等于") is not None:
            v = step["剪贴板不得等于"]
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                err(sn, "「剪贴板不得等于」必须是字符串数组（相对模板目录的落盘路径）")
            else:
                if not v:
                    warn(sn, "「剪贴板不得等于」是空数组，等于没写")
                if action != "保存剪贴板":
                    warn(sn, "「剪贴板不得等于」只在「动作=保存剪贴板」时生效")
                for fp in v:
                    # v2.4.2：通配符没有可静态验证的事实（匹配 0 个在首轮是正常的），
                    # 不告警，免得把「警告数」这个习惯性指标污染掉。
                    if any(ch in str(fp) for ch in "*?["):
                        continue
                    if not os.path.exists(os.path.join(tpl_dir, str(fp))):
                        warn(sn, f"「剪贴板不得等于」引用的文件尚不存在: {fp}（首轮未产出，属正常）")

        # --- 本步是否真的做事 ---
        does = (bool(action) or bool(step.get("文本输入")) or bool(step.get("点位图"))
                or bool(step.get("滚屏")) or str(step.get("截屏标志", "0")) == "1"
                or any(step.get(k) for k in ("必要点位", "消失点位", "稳定点位", "必要文本", "聚焦点位")))
        if not does:
            warn(sn, "本步既无动作、无输入、无点位图、无滚屏、也无门控，等于空转")

        # --- 常见误用：单击却没有可点对象（会点到上一步遗留的坐标）---
        if action == "单击" and not step.get("点位图") and not step.get("聚焦点位"):
            warn(sn, "动作「单击」既无点位图也无聚焦点位，会点到上一步遗留的鼠标位置")

    return errors, warns, stats


def print_check_report(config_path, errors, warns, stats):
    print(f"\n{'=' * 56}")
    print(f"静态校验: {config_path}")
    print(f"步骤 {stats['步骤']} 条｜模板引用 {stats['模板']} 处｜门控 {stats['门控']} 个｜动作 {stats['动作']} 个")
    print("-" * 56)
    if not errors and not warns:
        print("未发现问题，可以执行。")
    for sn, msg in errors:
        print(f"  [错误] 步骤 {sn}: {msg}")
    for sn, msg in warns:
        print(f"  [警告] 步骤 {sn}: {msg}")
    print("=" * 56)
    print(f"结论: {'不可执行（错误 %d 条）' % len(errors) if errors else '可执行'}"
          f"，另有 {len(warns)} 条警告")


def main():
    parser = argparse.ArgumentParser(
        description=f"{ENGINE_NAME} {ENGINE_VERSION} · 自动化工作流执行器（B 流程配置型公版引擎）")
    parser.add_argument("--config", default=DEFAULT_WF,
                        help="工作流配置文件路径（默认 wf.json，与 --stdin 二选一）")
    parser.add_argument("--stdin", action="store_true",
                        help="从标准输入读取配置 JSON（与 --config 二选一）")
    parser.add_argument("--from", dest="from_step", default="",
                        help="从指定步骤号起跑（含），用于断点续跑/单步调试，如 --from 6")
    parser.add_argument("--check", action="store_true",
                        help="只做静态校验（字段/模板/门控/依赖），不点鼠标、不切窗口")
    parser.add_argument("--report", default="",
                        help="把本次运行的结构化报告写成 JSON（每步耗时/置信度/结果）")
    parser.add_argument("--version", action="store_true", help="打印引擎版本与能力清单")
    args = parser.parse_args()

    if args.version:
        print(f"{ENGINE_NAME} {ENGINE_VERSION}")
        print(f"步骤字段 {len(STEP_FIELDS)} 个｜配置字段 {len(CONFIG_FIELDS)} 个｜动作 {len([a for a in ACTIONS if a])} 种")
        print(f"动作: {', '.join(a for a in ACTIONS if a)}")
        print(f"Python {sys.version.split()[0]}｜{sys.platform}")
        try:
            w, h = pyautogui.size()
            print(f"屏幕 {w}x{h}｜缩放 {pyautogui.screenshot().size}")
        except Exception as e:
            print(f"屏幕信息不可用: {e}")
        return 0

    if args.stdin:
        # 从 stdin 读取完整配置 JSON
        import sys as _sys
        stdin_text = _sys.stdin.read()
        if not stdin_text.strip():
            print("错误: stdin 为空")
            return 1
        try:
            config = json.loads(stdin_text)
        except json.JSONDecodeError as e:
            print(f"错误: stdin 不是合法 JSON: {e}")
            return 1
        print(f"从 stdin 读取配置（{len(stdin_text)} 字符）")
        config_path = None
    else:
        config_path = args.config
        if not os.path.isabs(config_path):
            # 相对路径按"调用目录优先、引擎目录兜底"解析：
            # 引擎已进 PATH，用户往往在实验目录下直接 `run_workflow.py --config wb.json`，
            # 若只认引擎目录会得到"配置文件不存在"，且报错路径与用户输入不符。
            cand = os.path.abspath(config_path)
            config_path = cand if os.path.exists(cand) else os.path.join(SCRIPT_DIR, config_path)
        if not os.path.exists(config_path):
            print(f"配置文件不存在: {config_path}")
            return 1
        print(f"读取配置: {config_path}")
        config = load_config(config_path)

    if not isinstance(config, dict):
        print("错误: 配置顶层必须是 JSON 对象")
        return 1

    # 循环块展开放在校验之前：让 --check 与执行看到同一份线性步骤
    config, n_expanded = expand_loops(config)
    if n_expanded:
        print(f"循环展开：{n_expanded} 步（展开后工作流共 {len(config.get('工作流', []))} 步）")

    if args.check:
        errors, warns, stats = check_config(config, config_path)
        print_check_report(config_path, errors, warns, stats)
        return 1 if errors else 0

    # 断点续跑：按步骤号过滤（步骤号可以是 "2.1" 这类小数，统一转 float 比较）
    if args.from_step:
        try:
            lo = float(args.from_step)
        except ValueError:
            print(f"错误: --from 不是数字: {args.from_step}")
            return 1
        total = len(config.get("工作流", []))

        def _keep(s):
            """步骤号兼容循环展开后的 r1.4 形式：先去掉 rN. 前缀再比数字。"""
            sn = str(s.get("步骤", ""))
            m = re.match(r"^r\d+\.(.+)$", sn)
            core = m.group(1) if m else sn
            try:
                return float(core) >= float(args.from_step)
            except ValueError:
                return sn.startswith(str(args.from_step))

        config["工作流"] = [s for s in config.get("工作流", []) if _keep(s)]
        print(f"断点续跑：从步骤 {args.from_step} 起，{len(config['工作流'])}/{total} 条")
        if not config["工作流"]:
            print("错误: 没有匹配的步骤")
            return 1

    result = execute_workflow(config, config_path)

    # 5 窗口终态：无论成功还是中止都必须校验。
    # 放在中止路径也生效是有意的 —— 「失败退出时窗口留在还原态」是最容易被忽略的副作用，
    # 下一次运行会从错误的窗口尺寸起步，所有相对量判据静默失真。
    term = config.get("窗口终态") or {}
    term_state = str(term.get("状态", "") or "")
    if term_state:
        pn = str(term.get("进程名") or config.get("进程名", "") or "")
        print(f"\n[窗口终态] 校验 {pn or '(未指定进程)'} → {term_state}")
        ch = _find_main_window(pn) if pn else 0
        if not ch:
            print(f"[窗口终态] 未找到 {pn} 的窗口，跳过（不计为失败）")
        elif term_state == "最大化":
            if ensure_maximized(ch, pn):
                print("[窗口终态] 通过")
            else:
                print("[窗口终态] 未达成 → 退出码置 1")
                result = False
        else:
            print(f"[窗口终态] 未实现的状态: {term_state}")

    if args.report:
        # 报告是产物，统一按调用目录落盘（与 --config 的解析规则一致），避免产物跑到引擎目录
        rp = os.path.abspath(args.report)
        # 中止时最后一步没走到收尾，补算耗时；并让结果字段反映真实结局
        if REC and REC.get("耗时") is None:
            REC["耗时"] = round(time.time() - REC.get("开始", time.time()), 2)
        if not result and REPORT.get("结果") in ("未完成", None):
            REPORT["结果"] = "中止"
        if REPORT.get("耗时") is None:
            REPORT["耗时"] = round(sum((s.get("耗时") or 0) for s in REPORT["步骤"]), 2)
        REPORT["退出码"] = 0 if result else 1
        try:
            os.makedirs(os.path.dirname(os.path.abspath(rp)), exist_ok=True)
            with open(rp, "w", encoding="utf-8") as f:
                json.dump(REPORT, f, ensure_ascii=False, indent=2)
            print(f"\n运行报告: {rp}（{len(REPORT['步骤'])} 步｜结果 {REPORT['结果']}）")
            slow = sorted([s for s in REPORT["步骤"] if s.get("耗时")], key=lambda s: -s["耗时"])[:3]
            if slow:
                print("  最慢三步: " + "｜".join(f"{s['步骤']}={s['耗时']}s" for s in slow))
        except OSError as e:
            print(f"警告: 报告写盘失败 {rp}: {e}")

    # 返回退出码供调用方（如 task_engine）判断成功/失败
    return 0 if result else 1


if __name__ == "__main__":
    # 早退（配置缺失/stdin 为空/JSON 非法）也必须非零，否则调用方会把"没跑"当"跑成功"
    sys.exit(main())
