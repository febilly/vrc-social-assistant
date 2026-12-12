"""深色主题：颜色常量 + ttk 样式（基于 clam 主题，Windows 上可完全自定义配色）+ 高DPI适配。"""
import ctypes
import hashlib
import math
import sys
import tkinter as tk
from tkinter import ttk, font as tkfont

SCALE = 1.0   # 像素尺寸缩放系数（系统 DPI / 96），init_scaling() 后生效


def enable_high_dpi():
    """声明进程 DPI 感知，避免 Windows 把 96DPI 渲染的窗口位图拉伸导致模糊。

    必须在创建任何窗口（tk.Tk()）之前调用。
    """
    if not hasattr(ctypes, "windll"):
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)  # PER_MONITOR_DPI_AWARE
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def init_scaling(root):
    """创建 Tk root 后调用：计算像素缩放系数并应用到 ttk 像素尺寸。"""
    global SCALE
    try:
        SCALE = max(1.0, root.winfo_fpixels("1i") / 96.0)
    except Exception:
        SCALE = 1.0
    return SCALE


def px(n):
    """把按 96DPI 设计的像素尺寸换算成当前 DPI 的实际像素。"""
    return int(n * SCALE)


BG        = "#1e1f22"   # 主背景
BG_ALT    = "#26282b"   # 列表/次级背景
BG_CARD   = "#2b2d31"   # 卡片/按钮
BG_INPUT  = "#131417"   # 输入框
BG_HOVER  = "#33363b"
BORDER    = "#3a3d42"
FG        = "#e6e7ea"
FG_DIM    = "#9aa0a8"
ACCENT    = "#5aa2ff"
OK        = "#3ba55d"
WARN      = "#faa61a"
ERR       = "#ed4245"
LINK      = "#6cb2ff"

CHIP_COLORS = ["#7bd88f", "#69c0ff", "#f5b971", "#e397de", "#66d9e5", "#ffd76e", "#b3a3ff"]
CHIP_BG = "#33363b"

# 规则标签的可选颜色（18 色，色相彼此错开，深色底上都清晰）
RULE_COLORS = [
    "#ff5c5c",  # 红
    "#ff8c4d",  # 橙
    "#ffb84d",  # 琥珀
    "#ffe14d",  # 黄
    "#d6ff4d",  # 黄绿
    "#8cff5c",  # 绿
    "#4dff88",  # 翠
    "#4dffd2",  # 薄荷
    "#4de5ff",  # 天青
    "#4db8ff",  # 天蓝
    "#5c8cff",  # 蓝
    "#8c5cff",  # 靛
    "#b84dff",  # 紫
    "#e55cff",  # 品红
    "#ff5cd6",  # 玫
    "#ff5c8c",  # 粉红
    "#c0c0c0",  # 灰
    "#ffffff",  # 白
]

FONT = "Microsoft YaHei UI"


def chip_color(name):
    return CHIP_COLORS[int(hashlib.md5(name.encode("utf-8")).hexdigest(), 16) % len(CHIP_COLORS)]


def add_tooltip(widget, text):
    """悬停提示（不占布局空间）。text 可以是返回字符串的函数，悬停时才取值（用于实时数据）。"""
    if not text:
        return
    tip = {"win": None}

    def enter(_):
        if tip["win"]:
            return
        shown = text() if callable(text) else text
        if not shown:
            return
        x = widget.winfo_rootx() + 10
        y = widget.winfo_rooty() + widget.winfo_height() + 2
        tw = tk.Toplevel(widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry("+%d+%d" % (x, y))
        tk.Label(tw, text=shown, background="#0f1011", foreground="#e6e7ea",
                 relief="flat", font=(FONT, 8), justify="left", padx=6, pady=3).pack()
        tip["win"] = tw

    def leave(_):
        if tip["win"]:
            tip["win"].destroy()
            tip["win"] = None

    widget.bind("<Enter>", enter, add="+")
    widget.bind("<Leave>", leave, add="+")


_INDICATOR_SIZE = 16          # 复选框/单选框边长（96DPI 下的像素）
_IND_FILL = BG_INPUT          # 方框底色
_IND_LINE = "#5c6068"         # 方框描边
_IND_LINE_HOVER = "#8a9099"
_IND_LINE_DISABLED = "#3a3d42"
_IND_MARK = "#ffffff"         # 勾 / 圆点
_IND_MARK_DISABLED = "#6b7078"


def _indicator_image(kind, checked, line, mark):
    """画一个复选框（kind="check"）或单选框（kind="radio"）指示器，返回 PIL RGBA 图。

    先按 4 倍尺寸画再缩小，边缘抗锯齿；背景透明，放在任何底色上都不露白边。
    """
    from PIL import Image, ImageDraw

    size = max(12, px(_INDICATOR_SIZE))
    k = 4
    big = size * k
    unit = big / 16.0                   # 以 16×16 的设计坐标作图
    img = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    stroke = max(k, int(round(1.2 * unit)))
    box = (unit * 0.5, unit * 0.5, big - unit * 0.5 - 1, big - unit * 0.5 - 1)
    if kind == "radio":
        d.ellipse(box, fill=_IND_FILL, outline=line, width=stroke)
        if checked:
            r = unit * 3.6
            c = big / 2.0
            d.ellipse((c - r, c - r, c + r, c + r), fill=mark)
    else:
        d.rounded_rectangle(box, radius=unit * 3, fill=_IND_FILL, outline=line, width=stroke)
        if checked:
            pts = [(unit * 3.8, unit * 8.4), (unit * 6.8, unit * 11.3), (unit * 12.3, unit * 5.2)]
            w = int(round(unit * 2.0))
            d.line(pts, fill=mark, width=w, joint="curve")
            for x, y in (pts[0], pts[-1]):      # 圆头线端
                d.ellipse((x - w / 2, y - w / 2, x + w / 2, y + w / 2), fill=mark)
    img = img.resize((size, size), Image.LANCZOS)
    out = Image.new("RGBA", (size + px(6), size), (0, 0, 0, 0))   # 右侧透明留白 = 与文字的间距
    out.paste(img, (0, 0))
    return out


def _globe_image(size_96=17, color=FG_DIM):
    """画一个带经纬度线的线框地球图标，返回 PIL RGBA 图（4x 超采样抗锯齿）。"""
    from PIL import Image, ImageDraw

    size = max(14, px(size_96))
    k = 4
    big = size * k
    unit = big / 16.0
    stroke = max(k, int(round(1.15 * unit)))
    cx = cy = big / 2.0
    r = big / 2.0 - unit * 0.85

    # 先画在透明画布上，并用圆形遮罩裁切内部经纬线，避免超出外圆
    inner = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    di = ImageDraw.Draw(inner)
    # 中央经线
    di.line((cx, cy - r, cx, cy + r), fill=color, width=stroke)
    # 两侧弧形经线（内接椭圆）
    rx = r * 0.50
    di.ellipse((cx - rx, cy - r, cx + rx, cy + r), outline=color, width=stroke)
    # 赤道线
    di.line((cx - r, cy, cx + r, cy), fill=color, width=stroke)
    # 南北纬线（略微向极点弯曲的弧线效果：使用大半径上下偏移椭圆，或干净的上下纬线）
    lat_y = r * 0.48
    di.line((cx - r, cy - lat_y, cx + r, cy - lat_y), fill=color, width=stroke)
    di.line((cx - r, cy + lat_y, cx + r, cy + lat_y), fill=color, width=stroke)

    mask = Image.new("L", (big, big), 0)
    dm = ImageDraw.Draw(mask)
    dm.ellipse((cx - r, cy - r, cx + r, cy + r), fill=255)

    out = Image.new("RGBA", (big, big), (0, 0, 0, 0))
    out.paste(inner, (0, 0), mask)
    do = ImageDraw.Draw(out)
    # 最后描一遍清晰的外圆轮廓
    do.ellipse((cx - r, cy - r, cx + r, cy + r), outline=color, width=stroke)
    return out.resize((size, size), Image.LANCZOS)


def globe_icon_image(root, size=17, color=FG_DIM):
    """返回缓存在 root 上的线框地球 PhotoImage（无 Pillow 时返回 None）。"""
    try:
        from PIL import ImageTk
    except Exception:
        return None
    cache = getattr(root, "_globe_images", None)
    if cache is None:
        cache = {}
        root._globe_images = cache
    key = (int(size), str(color), round(SCALE, 3))
    img = cache.get(key)
    if img is None:
        img = ImageTk.PhotoImage(_globe_image(size_96=size, color=color), master=root)
        cache[key] = img
    return img


def _install_indicators(root, style):
    """把 clam 主题自带的小号复选框/单选框换成深色方框 + 白色勾（圆框 + 白点）的图片指示器。"""
    try:
        from PIL import ImageTk
    except Exception:
        return
    images = getattr(root, "_indicator_images", None)
    if images is None:
        images = {}
        for kind in ("check", "radio"):
            for name, checked, line, mark in (
                ("off", False, _IND_LINE, _IND_MARK),
                ("off_hover", False, _IND_LINE_HOVER, _IND_MARK),
                ("off_focus", False, ACCENT, _IND_MARK),
                ("off_disabled", False, _IND_LINE_DISABLED, _IND_MARK_DISABLED),
                ("on", True, _IND_LINE, _IND_MARK),
                ("on_hover", True, _IND_LINE_HOVER, _IND_MARK),
                ("on_focus", True, ACCENT, _IND_MARK),
                ("on_disabled", True, _IND_LINE_DISABLED, _IND_MARK_DISABLED),
            ):
                images[(kind, name)] = ImageTk.PhotoImage(
                    _indicator_image(kind, checked, line, mark), master=root)
        root._indicator_images = images   # 保持引用，否则图片会被回收

    for kind, widget in (("check", "Checkbutton"), ("radio", "Radiobutton")):
        element = "Dark.%s.indicator" % widget
        if element not in style.element_names():
            img = lambda n: images[(kind, n)]
            style.element_create(
                element, "image", img("off"),
                ("selected", "disabled", img("on_disabled")),
                ("disabled", img("off_disabled")),
                ("selected", "focus", img("on_focus")),
                ("focus", img("off_focus")),
                ("selected", "active", img("on_hover")),
                ("selected", img("on")),
                ("active", img("off_hover")),
                sticky="w",
            )
        style.layout("T" + widget, [
            ("%s.padding" % widget, {"sticky": "nswe", "children": [
                (element, {"side": "left", "sticky": ""}),
                ("%s.focus" % widget, {"side": "left", "sticky": "w", "children": [
                    ("%s.label" % widget, {"sticky": "nswe"}),
                ]}),
            ]}),
        ])


def _spin_arrow_image(direction, bg_color, fg_color, border_color):
    """画一个高 DPI 清晰抗锯齿的 Spinbox 上/下微调箭头按钮，返回 PIL RGBA 图。"""
    from PIL import Image, ImageDraw

    w = max(16, px(18))
    h = max(10, px(11))
    k = 4
    bw, bh = w * k, h * k
    img = Image.new("RGBA", (bw, bh), bg_color)
    d = ImageDraw.Draw(img)

    # 左侧与中缝细分隔线，让上下按钮层次清晰
    line_w = max(1, int(round(k * 0.75)))
    d.line([(0, 0), (0, bh - 1)], fill=border_color, width=line_w)
    if direction == "up":
        d.line([(0, bh - 1), (bw - 1, bh - 1)], fill=border_color, width=line_w)

    cx = bw / 2.0
    cy = bh / 2.0
    span_x = bw * 0.24
    span_y = bh * 0.20
    stroke = max(k, int(round(min(bw, bh) * 0.13)))
    if direction == "up":
        pts = [
            (cx - span_x, cy + span_y * 0.85),
            (cx, cy - span_y * 0.95),
            (cx + span_x, cy + span_y * 0.85),
        ]
    else:
        pts = [
            (cx - span_x, cy - span_y * 0.85),
            (cx, cy + span_y * 0.95),
            (cx + span_x, cy - span_y * 0.85),
        ]
    d.line(pts, fill=fg_color, width=stroke, joint="curve")
    r = stroke / 2.0
    for x, y in (pts[0], pts[-1]):
        d.ellipse((x - r, y - r, x + r, y + r), fill=fg_color)
    return img.resize((w, h), Image.LANCZOS)


def _install_spinbox_arrows(root, style):
    """将 clam 主题固定 10px（无 DPI 感知）的 Spinbox 上下箭头替换为高 DPI 抗锯齿箭头按钮。"""
    try:
        from PIL import ImageTk
    except Exception:
        return
    images = getattr(root, "_spinbox_arrow_images", None)
    scale_key = round(SCALE, 3)
    if images is None or getattr(root, "_spinbox_arrow_scale", None) != scale_key:
        images = {}
        for direction in ("up", "down"):
            for state, bg_c, fg_c in (
                ("normal", BG_CARD, FG),
                ("active", BG_HOVER, "#ffffff"),
                ("pressed", "#3e4249", "#ffffff"),
                ("disabled", BG_ALT, "#60656e"),
            ):
                images[(direction, state)] = ImageTk.PhotoImage(
                    _spin_arrow_image(direction, bg_c, fg_c, BORDER),
                    master=root,
                )
        root._spinbox_arrow_images = images
        root._spinbox_arrow_scale = scale_key

    for direction, suffix in (("up", "uparrow"), ("down", "downarrow")):
        element = "Dark.Spinbox.%s" % suffix
        if element not in style.element_names():
            img = lambda st, d=direction: images[(d, st)]
            style.element_create(
                element, "image", img("normal"),
                ("disabled", img("disabled")),
                ("pressed", img("pressed")),
                ("active", img("active")),
                sticky="",
            )

    style.layout("TSpinbox", [
        ("Spinbox.field", {"side": "top", "sticky": "nswe", "children": [
            ("null", {"side": "right", "sticky": "ns", "children": [
                ("Dark.Spinbox.uparrow", {"side": "top", "sticky": "e"}),
                ("Dark.Spinbox.downarrow", {"side": "bottom", "sticky": "e"}),
            ]}),
            ("Spinbox.padding", {"sticky": "nswe", "children": [
                ("Spinbox.textarea", {"sticky": "nswe"}),
            ]}),
        ]}),
    ])


def apply_dark_style(root):
    # Tk 原生控件全局后备样式（确保 Combobox 弹出列表、Listbox、Text、Menu 等在 Windows 下不回退到默认白色）
    for pattern, value in [
        ("*ComboboxPopdown.background", BG),
        ("*TCombobox*Listbox.background", BG_INPUT),
        ("*TCombobox*Listbox.foreground", FG),
        ("*TCombobox*Listbox.selectBackground", "#34435c"),
        ("*TCombobox*Listbox.selectForeground", FG),
        ("*TCombobox*Listbox.relief", "flat"),
        ("*TCombobox*Listbox.borderWidth", 0),
        ("*TCombobox*Listbox.highlightThickness", 1),
        ("*TCombobox*Listbox.highlightBackground", BORDER),
        ("*TCombobox*Listbox.highlightColor", BORDER),
        ("*TCombobox*Listbox.font", (FONT, 9)),
        ("*ComboboxListbox.background", BG_INPUT),
        ("*ComboboxListbox.foreground", FG),
        ("*ComboboxListbox.selectBackground", "#34435c"),
        ("*ComboboxListbox.selectForeground", FG),
        ("*ComboboxListbox.relief", "flat"),
        ("*ComboboxListbox.borderWidth", 0),
        ("*ComboboxListbox.highlightThickness", 1),
        ("*ComboboxListbox.highlightBackground", BORDER),
        ("*ComboboxListbox.highlightColor", BORDER),
        ("*ComboboxListbox.font", (FONT, 9)),
        ("*Listbox.background", BG_INPUT),
        ("*Listbox.foreground", FG),
        ("*Listbox.selectBackground", "#34435c"),
        ("*Listbox.selectForeground", FG),
        ("*Listbox.relief", "flat"),
        ("*Listbox.highlightBackground", BORDER),
        ("*Listbox.highlightColor", ACCENT),
        ("*Text.background", BG_INPUT),
        ("*Text.foreground", FG),
        ("*Text.insertBackground", FG),
        ("*Text.selectBackground", "#34435c"),
        ("*Text.selectForeground", FG),
        ("*Text.highlightBackground", BORDER),
        ("*Text.highlightColor", ACCENT),
        ("*Entry.background", BG_INPUT),
        ("*Entry.foreground", FG),
        ("*Entry.insertBackground", FG),
        ("*Entry.selectBackground", "#34435c"),
        ("*Entry.selectForeground", FG),
        ("*Menu.background", "#0f1011"),
        ("*Menu.foreground", FG),
        ("*Menu.activeBackground", BG_HOVER),
        ("*Menu.activeForeground", FG),
        ("*Toplevel.background", BG),
    ]:
        root.option_add(pattern, value)

    style = ttk.Style(root)
    try:
        style.theme_use("clam")
    except tk.TclError:
        pass

    style.configure(".", background=BG, foreground=FG, bordercolor=BORDER,
                    lightcolor=BG, darkcolor=BG, troughcolor=BG_ALT,
                    focuscolor=ACCENT, selectbackground="#3b5a7a", selectforeground=FG,
                    font=(FONT, 9))
    style.configure("TFrame", background=BG)
    style.configure("TLabel", background=BG, foreground=FG)
    style.configure("Dim.TLabel", background=BG, foreground=FG_DIM)
    style.configure("Head.TLabel", background=BG, foreground=FG, font=(FONT, 10, "bold"))

    style.configure("TButton", background=BG_CARD, foreground=FG, borderwidth=1,
                    bordercolor=BG_CARD, lightcolor=BG_CARD, darkcolor=BG_CARD,
                    focuscolor=ACCENT, padding=(px(10), px(4)), relief="flat")
    style.map("TButton",
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)],
              lightcolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)],
              darkcolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)])
    style.configure("Tool.TButton", background=BG_CARD, foreground=FG, borderwidth=1,
                    bordercolor=BG_CARD, lightcolor=BG_CARD, darkcolor=BG_CARD,
                    focuscolor=ACCENT, padding=(px(7), px(3)), relief="flat", font=(FONT, 9))
    style.map("Tool.TButton",
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)],
              lightcolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)],
              darkcolor=[("focus", ACCENT), ("active", BG_HOVER), ("disabled", BG_ALT)])
    style.configure("Accent.TButton", background="#2d5a9e", foreground="#ffffff", borderwidth=1,
                    bordercolor="#2d5a9e", lightcolor="#2d5a9e", darkcolor="#2d5a9e",
                    focuscolor="#ffffff")
    style.map("Accent.TButton",
              background=[("active", "#3a6cbb"), ("disabled", BG_CARD)],
              bordercolor=[("focus", "#99c8ff"), ("active", "#3a6cbb"), ("disabled", BG_CARD)],
              lightcolor=[("focus", "#99c8ff"), ("active", "#3a6cbb"), ("disabled", BG_CARD)],
              darkcolor=[("focus", "#99c8ff"), ("active", "#3a6cbb"), ("disabled", BG_CARD)])

    style.configure("TEntry", fieldbackground=BG_INPUT, foreground=FG,
                    insertcolor=FG, bordercolor=BORDER, lightcolor=BORDER, darkcolor=BORDER,
                    padding=px(3))
    style.map("TEntry",
              fieldbackground=[("readonly", BG_ALT), ("disabled", BG_ALT)],
              foreground=[("readonly", FG), ("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)], lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)])
    style.configure("TText", background=BG_INPUT, foreground=FG)

    # 下拉选择框（深色背景、暗色输入底色、只读状态与弹出列表完全适配）
    style.configure("TCombobox",
                    fieldbackground=BG_INPUT,
                    background=BG_CARD,
                    foreground=FG,
                    arrowcolor=FG,
                    arrowsize=px(14),
                    bordercolor=BORDER,
                    lightcolor=BORDER,
                    darkcolor=BORDER,
                    insertcolor=FG,
                    relief="flat",
                    padding=(px(6), px(3)))
    style.map("TCombobox",
              fieldbackground=[("readonly", "focus", BG_INPUT),
                               ("readonly", BG_INPUT),
                               ("disabled", BG_ALT)],
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              arrowcolor=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)],
              selectbackground=[("readonly", BG_INPUT)],
              selectforeground=[("readonly", FG)])

    # 微调数值框（显式设置 DPI 感知的 arrowsize，并安装高 DPI 抗锯齿箭头按钮）
    style.configure("TSpinbox",
                    fieldbackground=BG_INPUT,
                    background=BG_CARD,
                    foreground=FG,
                    arrowcolor=FG,
                    arrowsize=px(12),
                    bordercolor=BORDER,
                    lightcolor=BORDER,
                    darkcolor=BORDER,
                    insertcolor=FG,
                    relief="flat",
                    padding=px(3))
    style.map("TSpinbox",
              fieldbackground=[("readonly", BG_INPUT), ("disabled", BG_ALT)],
              background=[("active", BG_HOVER), ("disabled", BG_ALT)],
              foreground=[("disabled", FG_DIM)],
              arrowcolor=[("disabled", FG_DIM)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)])
    _install_spinbox_arrows(root, style)

    style.configure("TCheckbutton", background=BG, foreground=FG, focuscolor=ACCENT)
    style.map("TCheckbutton", background=[("active", BG)],
              foreground=[("disabled", FG_DIM)])
    style.configure("TRadiobutton", background=BG, foreground=FG, focuscolor=ACCENT)
    style.map("TRadiobutton", background=[("active", BG)],
              foreground=[("disabled", FG_DIM)])
    _install_indicators(root, style)

    style.configure("Treeview", background=BG_ALT, fieldbackground=BG_ALT,
                    foreground=FG, borderwidth=1, bordercolor=BORDER,
                    lightcolor=BORDER, darkcolor=BORDER, focuscolor=ACCENT,
                    rowheight=px(26))
    style.configure("Treeview.Heading", background=BG_CARD, foreground=FG_DIM,
                    borderwidth=0, padding=(px(4), px(3)))
    style.map("Treeview", background=[("selected", "#34435c")],
              foreground=[("selected", FG)],
              fieldbackground=[("disabled", BG_ALT)],
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", ACCENT)],
              darkcolor=[("focus", ACCENT)])

    style.configure("TNotebook", background=BG, borderwidth=0, tabmargins=(px(6), px(6), px(6), 0))
    # 未选中标签：与页面同色的扁平暗灰；选中标签：更亮、更大、无描边 —— 明确区分
    style.configure("TNotebook.Tab", background=BG, foreground=FG_DIM,
                    padding=(px(12), px(5)), borderwidth=0,
                    lightcolor=BG, darkcolor=BG, bordercolor=BG,
                    focuscolor=ACCENT)
    style.map("TNotebook.Tab",
              background=[("selected", BG_HOVER)],
              foreground=[("selected", FG)],
              lightcolor=[("selected", "focus", ACCENT), ("selected", BG_HOVER)],
              darkcolor=[("selected", "focus", ACCENT), ("selected", BG_HOVER)],
              bordercolor=[("selected", "focus", ACCENT), ("selected", BG_HOVER)],
              padding=[("selected", (px(16), px(7)))],
              expand=[("selected", (px(1), px(1), px(1), 0))])

    style.configure("TLabelframe", background=BG, borderwidth=0)
    style.configure("TLabelframe.Label", background=BG, foreground=FG_DIM)
    style.configure("TSeparator", background=BORDER)
    style.configure("Horizontal.TScale", background=BG, troughcolor=BG_ALT,
                    bordercolor=BORDER, lightcolor=ACCENT, darkcolor=ACCENT,
                    focuscolor=ACCENT,
                    sliderlength=px(20), arrowsize=px(14), gripcount=0)
    style.map("Horizontal.TScale",
              bordercolor=[("focus", ACCENT)],
              lightcolor=[("focus", "#7bb8ff")],
              darkcolor=[("focus", "#7bb8ff")])
    style.layout("Vertical.TScrollbar", [
        ("Vertical.Scrollbar.trough", {"sticky": "ns", "children": [
            ("Vertical.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
        ]}),
    ])
    style.layout("Horizontal.TScrollbar", [
        ("Horizontal.Scrollbar.trough", {"sticky": "we", "children": [
            ("Horizontal.Scrollbar.thumb", {"expand": "1", "sticky": "nswe"}),
        ]}),
    ])
    style.configure("TScrollbar",
                    background="#444850",
                    troughcolor=BG,
                    bordercolor=BG,
                    lightcolor="#444850",
                    darkcolor="#444850",
                    arrowcolor=FG_DIM,
                    arrowsize=px(9),
                    gripcount=0,
                    borderwidth=0,
                    relief="flat")
    style.map("TScrollbar",
              background=[("pressed", "#78808d"), ("active", "#5e646e"), ("disabled", BG)],
              lightcolor=[("pressed", "#78808d"), ("active", "#5e646e"), ("disabled", BG)],
              darkcolor=[("pressed", "#78808d"), ("active", "#5e646e"), ("disabled", BG)])


def _ui_font(widget=None, size=9, weight="normal"):
    """缓存当前 Tk root 下的测量字体，避免重复创建 Font 对象。"""
    root = widget.winfo_toplevel() if widget is not None else tk._default_root
    key = (int(size), str(weight))
    if root is not None:
        cache = getattr(root, "_measure_fonts", None)
        if cache is None:
            cache = {}
            root._measure_fonts = cache
        f = cache.get(key)
        if f is not None:
            return f
        f = tkfont.Font(root=root, family=FONT, size=size, weight=weight)
        cache[key] = f
        return f
    return tkfont.Font(family=FONT, size=size, weight=weight)


def measure_text(text, widget=None, size=9, weight="normal"):
    """按界面字体精确测量文本像素宽度。"""
    try:
        return int(_ui_font(widget, size=size, weight=weight).measure(str(text or "")))
    except Exception:
        s = str(text or "")
        return px(sum(12 if ord(c) > 127 else 7 for c in s))


def btn(parent, text, command, style="Tool.TButton", min_chars=4):
    """按实际文字宽度自适应的 ttk 按钮：避免 clam 主题固定宽或粗估字符数导致的过宽与挤压。"""
    width = -int(min_chars) if min_chars and int(min_chars) > 0 else 0
    return ttk.Button(parent, text=text, command=command, style=style, width=width)


def combo_width(values, widget=None, min_w=6, max_w=38, extra=2):
    """根据下拉候选项的实际像素宽度计算合适的 ttk.Combobox width（字符单位）。"""
    items = [str(v or "") for v in (values or ())]
    if not items:
        return int(min_w)
    try:
        f = _ui_font(widget, size=9)
        zero_w = max(1, f.measure("0"))
        max_px = max(f.measure(s) for s in items)
        chars = int(math.ceil(max_px / float(zero_w))) + int(extra)
    except Exception:
        chars = max(sum(2 if ord(c) > 127 else 1 for c in s) for s in items) + int(extra)
    return max(int(min_w), min(int(max_w), chars))


def bind_wraplength(label, container=None, pad=16, min_w=120):
    """随容器宽度动态调整 Label 的 wraplength，避免不同语言长文案被裁切或超宽。"""
    target = container if container is not None else label.master
    pad_px = px(pad)
    min_px = px(min_w)
    state = {"last": 0}

    def _update(event=None):
        try:
            if not label.winfo_exists() or not target.winfo_exists():
                return
            w = event.width if (event is not None and event.widget is target) else target.winfo_width()
            if w <= 1:
                return
            new_wrap = max(min_px, w - pad_px)
            if abs(new_wrap - state["last"]) >= 4:
                state["last"] = new_wrap
                label.configure(wraplength=new_wrap)
        except tk.TclError:
            pass

    target.bind("<Configure>", _update, add="+")
    label.after_idle(_update)
    return _update


def fit_tree_columns(tree, specs):
    """批量配置 Treeview 列头与宽度，确保各语言列头文字不被截断。

    specs: [(col_id, heading_text, base_width_96dpi, anchor, stretch), ...]
    """
    for col, text, base_w, anchor, stretch in specs:
        hdr_w = measure_text(text, tree, size=9) + px(14)
        w = max(px(base_w), hdr_w)
        min_w = min(w, max(px(36), hdr_w))
        tree.heading(col, text=text)
        tree.column(col, width=w, minwidth=min_w, anchor=anchor, stretch=stretch)


class FlowFrame(ttk.Frame):
    """自动换行流式容器：按当前可用宽度将子控件排成一行或多行，不裁剪、不挤压。"""

    def __init__(self, parent, hgap=4, vgap=4):
        super().__init__(parent)
        self._hgap = px(hgap)
        self._vgap = px(vgap)
        self._items = []
        self._last_width = 0
        self._deferred_relayout = False
        self.bind("<Configure>", self._on_configure)
        self.bind("<Map>", self._on_map)

    def add(self, widget, gap_before=0):
        self._items.append((widget, px(gap_before)))
        return widget

    def clear(self):
        for w, _ in self._items:
            w.destroy()
        self._items.clear()
        self._last_width = 0

    def _run_deferred_relayout(self):
        self._deferred_relayout = False
        try:
            if self.winfo_exists() and self.winfo_width() > 1:
                self._last_width = self.winfo_width()
                self.relayout(self._last_width)
        except tk.TclError:
            pass

    def _on_map(self, _event=None):
        if not self._deferred_relayout:
            self._deferred_relayout = True
            self.after_idle(self._run_deferred_relayout)

    def _on_configure(self, event=None):
        width = event.width if event is not None else self.winfo_width()
        if width <= 1 or width == self._last_width:
            return
        self._last_width = width
        self.relayout(width)

    def relayout(self, width=None):
        if width is None:
            width = self.winfo_width()
        if width <= 1:
            width = max(self.winfo_reqwidth(), px(700))
            if not self._deferred_relayout:
                self._deferred_relayout = True
                self.after_idle(self._run_deferred_relayout)
        x = 0
        y = 0
        row_h = 0
        for w, extra_gap in self._items:
            if not w.winfo_exists():
                continue
            rw = w.winfo_reqwidth()
            rh = w.winfo_reqheight()
            step_x = (self._hgap + extra_gap) if x > 0 else 0
            if x > 0 and x + step_x + rw > width:
                x = 0
                y += row_h + self._vgap
                row_h = 0
                step_x = 0
            x += step_x
            w.place(x=x, y=y)
            x += rw
            if rh > row_h:
                row_h = rh
        total_h = y + row_h if self._items else 0
        if total_h > 0:
            self.configure(height=total_h)


class AutoScrollbar(tk.Canvas):
    """现代极简深色垂直滚动条：圆角胶囊滑块、无箭头、不可滚动时自动隐藏、严禁越界拖动。"""

    _THUMB_IDLE = "#444850"
    _THUMB_HOVER = "#5f6570"
    _THUMB_DRAG = "#7a8290"

    def __init__(self, parent, command=None, orient="vertical", bg=BG, width=None, auto_hide=True):
        self._bar_w = int(width) if width is not None else max(8, px(10))
        super().__init__(
            parent,
            width=self._bar_w,
            height=1,
            bg=bg,
            highlightthickness=0,
            bd=0,
            relief="flat",
        )
        self._command = command
        self._orient = orient
        self._auto_hide = bool(auto_hide)
        self._first = 0.0
        self._last = 1.0
        self._needed = False
        self._hover = False
        self._dragging = False
        self._drag_start_y = 0
        self._drag_start_first = 0.0
        self._thumb_y1 = 0.0
        self._thumb_y2 = 0.0
        self._mgr = None
        self._pack_info = None
        self._hidden = False

        self.bind("<Configure>", self._redraw)
        self.bind("<Enter>", self._on_enter)
        self.bind("<Leave>", self._on_leave)
        self.bind("<ButtonPress-1>", self._on_press)
        self.bind("<B1-Motion>", self._on_motion)
        self.bind("<ButtonRelease-1>", self._on_release)

    def grid(self, *args, **kwargs):
        self._mgr = "grid"
        super().grid(*args, **kwargs)
        if self._auto_hide and not self._needed:
            self._hidden = True
            super().grid_remove()
        else:
            self._hidden = False

    def pack(self, *args, **kwargs):
        self._mgr = "pack"
        super().pack(*args, **kwargs)
        try:
            self._pack_info = self.pack_info()
        except tk.TclError:
            self._pack_info = dict(kwargs)
        if self._auto_hide and not self._needed:
            self._hidden = True
            super().pack_forget()
        else:
            self._hidden = False

    def _hide(self):
        if self._hidden:
            return
        mgr = self._mgr or self.winfo_manager()
        if mgr == "grid":
            self._mgr = "grid"
            self._hidden = True
            try:
                super().grid_remove()
            except tk.TclError:
                pass
        elif mgr == "pack":
            self._mgr = "pack"
            try:
                self._pack_info = self.pack_info()
            except tk.TclError:
                pass
            self._hidden = True
            try:
                super().pack_forget()
            except tk.TclError:
                pass

    def _show(self):
        if not self._hidden:
            return
        if self._mgr == "grid":
            self._hidden = False
            try:
                super().grid()
            except tk.TclError:
                pass
        elif self._mgr == "pack":
            self._hidden = False
            try:
                super().pack(**(self._pack_info or {"side": "right", "fill": "y"}))
            except tk.TclError:
                pass

    def set(self, first, last):
        try:
            f = max(0.0, min(1.0, float(first)))
            l = max(f, min(1.0, float(last)))
        except (TypeError, ValueError):
            f, l = 0.0, 1.0
        self._first = f
        self._last = l
        self._needed = (l - f) < 0.999 and not (f <= 0.0005 and l >= 0.9995)
        if self._auto_hide:
            if self._needed:
                self._show()
            else:
                self._hide()
        self._redraw()

    def _thumb_color(self):
        if self._dragging:
            return self._THUMB_DRAG
        if self._hover:
            return self._THUMB_HOVER
        return self._THUMB_IDLE

    def _redraw(self, _event=None):
        try:
            if not self.winfo_exists():
                return
            self.delete("all")
            if not self._needed:
                self._thumb_y1 = 0.0
                self._thumb_y2 = 0.0
                return
            w = max(self._bar_w, self.winfo_width())
            h = self.winfo_height()
            if h <= 4:
                return
            pad_y = max(2, px(2))
            usable_h = max(1.0, float(h - pad_y * 2))
            span = max(0.0, min(1.0, self._last - self._first))
            min_thumb = min(usable_h, float(max(20, px(24))))
            thumb_h = max(min_thumb, usable_h * span)
            movable = max(0.0, usable_h - thumb_h)
            max_first = max(1e-6, 1.0 - span)
            ratio = max(0.0, min(1.0, self._first / max_first))
            y1 = pad_y + movable * ratio
            y2 = y1 + thumb_h
            self._thumb_y1 = y1
            self._thumb_y2 = y2

            thumb_w = max(4, int(round(w * 0.56)))
            x1 = (w - thumb_w) / 2.0
            x2 = x1 + thumb_w
            r = min(thumb_w / 2.0, (y2 - y1) / 2.0)
            color = self._thumb_color()
            if y2 - y1 <= r * 2.0 + 0.5:
                self.create_oval(x1, y1, x2, y2, fill=color, outline="")
            else:
                self.create_oval(x1, y1, x2, y1 + r * 2.0, fill=color, outline="")
                self.create_oval(x1, y2 - r * 2.0, x2, y2, fill=color, outline="")
                self.create_rectangle(x1, y1 + r, x2, y2 - r, fill=color, outline="")
        except tk.TclError:
            pass

    def _moveto_clamped(self, frac):
        if not self._needed or not callable(self._command):
            return
        span = max(0.0, min(1.0, self._last - self._first))
        max_first = max(0.0, 1.0 - span)
        clamped = max(0.0, min(max_first, float(frac)))
        try:
            self._command("moveto", clamped)
        except tk.TclError:
            pass

    def _on_enter(self, _event=None):
        self._hover = True
        self._redraw()

    def _on_leave(self, _event=None):
        self._hover = False
        if not self._dragging:
            self._redraw()

    def _on_press(self, event):
        if not self._needed:
            return
        self._dragging = True
        self._drag_start_y = event.y
        if self._thumb_y1 <= event.y <= self._thumb_y2:
            self._drag_start_first = self._first
        else:
            pad_y = max(2, px(2))
            usable_h = max(1.0, float(self.winfo_height() - pad_y * 2))
            thumb_h = max(1.0, self._thumb_y2 - self._thumb_y1)
            movable = max(1.0, usable_h - thumb_h)
            span = max(0.0, min(1.0, self._last - self._first))
            max_first = max(0.0, 1.0 - span)
            target_ratio = max(0.0, min(1.0, (event.y - pad_y - thumb_h / 2.0) / movable))
            new_first = target_ratio * max_first
            self._drag_start_first = new_first
            self._moveto_clamped(new_first)
        self._redraw()

    def _on_motion(self, event):
        if not self._dragging or not self._needed:
            return
        pad_y = max(2, px(2))
        usable_h = max(1.0, float(self.winfo_height() - pad_y * 2))
        thumb_h = max(1.0, self._thumb_y2 - self._thumb_y1)
        movable = max(1.0, usable_h - thumb_h)
        span = max(0.0, min(1.0, self._last - self._first))
        max_first = max(0.0, 1.0 - span)
        delta_first = ((event.y - self._drag_start_y) / movable) * max_first
        self._moveto_clamped(self._drag_start_first + delta_first)

    def _on_release(self, _event=None):
        if not self._dragging:
            return
        self._dragging = False
        self._redraw()


def _install_wheel_dispatcher(widget):
    """在顶层窗口安装一次滚轮分发器：仅在真正可滚动的容器上滚动，避免 bind_all 泄漏。"""
    try:
        top = widget.winfo_toplevel()
    except tk.TclError:
        return
    if getattr(top, "_vrc_wheel_installed", False):
        return
    top._vrc_wheel_installed = True

    def _dispatch(event):
        w = event.widget
        while w is not None:
            try:
                if not w.winfo_exists():
                    return
                cls = w.winfo_class()
            except tk.TclError:
                return
            if cls in ("Listbox", "Text", "Treeview"):
                try:
                    f, l = w.yview()
                    if (l - f) < 0.999:
                        return  # 让原生可滚动控件自行处理
                except Exception:
                    return
            if isinstance(w, ScrollableFrame):
                if w.is_scrollable:
                    w._on_wheel(event)
                    return "break"
            if w is top:
                break
            w = getattr(w, "master", None)

    top.bind("<MouseWheel>", _dispatch, add="+")


class ScrollableFrame(ttk.Frame):
    """防越界可滚动容器：内容未超出视口时自动隐藏滚动条并锁死在顶部，杜绝拖出空白区域。"""

    def __init__(
        self,
        parent,
        bg=BG,
        inner_bg=None,
        border=False,
        canvas_width=None,
        canvas_height=None,
        pad_right=2,
        fill_viewport=False,
        fit_child_height=False,
    ):
        super().__init__(parent)
        self._bg = bg
        self._border = bool(border)
        self._pad_right = int(pad_right)
        self._fill_viewport = bool(fill_viewport)
        self._fit_child_height = bool(fit_child_height)
        self._scrollable = False
        self._content_h = 1
        self._view_h = 1
        self._sync_pending = False
        self._last_layout = None

        self.columnconfigure(0, weight=1)
        self.rowconfigure(0, weight=1)

        c_kwargs = {
            "bg": bg,
            "bd": 0,
            "highlightthickness": 1 if self._border else 0,
        }
        if self._border:
            c_kwargs["highlightbackground"] = BORDER
            c_kwargs["highlightcolor"] = BORDER
        if canvas_width is not None:
            c_kwargs["width"] = int(canvas_width)
        if canvas_height is not None:
            c_kwargs["height"] = int(canvas_height)

        self.canvas = tk.Canvas(self, **c_kwargs)
        self.scrollbar = AutoScrollbar(self, command=self._on_scrollbar_cmd, bg=bg)
        if inner_bg is not None:
            self.inner = tk.Frame(self.canvas, bg=inner_bg)
        else:
            self.inner = ttk.Frame(self.canvas)

        self._win_id = self.canvas.create_window((0, 0), window=self.inner, anchor="nw", tags="inner")
        self.canvas.configure(yscrollcommand=self._on_canvas_yscroll)

        self.canvas.grid(row=0, column=0, sticky="nsew")
        self.scrollbar.grid(row=0, column=1, sticky="ns")

        self.canvas.bind("<Configure>", self._schedule_sync, add="+")
        self.canvas.bind("<Map>", self._on_map, add="+")
        self.inner.bind("<Configure>", self._schedule_sync, add="+")
        _install_wheel_dispatcher(self)

    @property
    def is_scrollable(self):
        return self._scrollable

    def _max_top_frac(self):
        if self._content_h <= self._view_h or self._content_h <= 0:
            return 0.0
        return max(0.0, 1.0 - float(self._view_h) / float(self._content_h))

    def _on_canvas_yscroll(self, first, last):
        if not self._scrollable:
            self.scrollbar.set(0.0, 1.0)
            return
        self.scrollbar.set(first, last)

    def _on_scrollbar_cmd(self, *args):
        if not self._scrollable or not args:
            try:
                self.canvas.yview_moveto(0.0)
            except tk.TclError:
                pass
            return
        cmd = args[0]
        try:
            if cmd == "moveto" and len(args) >= 2:
                frac = max(0.0, min(self._max_top_frac(), float(args[1])))
                self.canvas.yview_moveto(frac)
            else:
                self.canvas.yview(*args)
                self._clamp_yview()
        except (tk.TclError, ValueError):
            pass

    def _clamp_yview(self):
        if not self._scrollable:
            self.canvas.yview_moveto(0.0)
            return
        first, _last = self.canvas.yview()
        max_f = self._max_top_frac()
        if first < 0.0:
            self.canvas.yview_moveto(0.0)
        elif first > max_f:
            self.canvas.yview_moveto(max_f)

    def _on_wheel(self, event):
        if not self._scrollable:
            return
        delta = getattr(event, "delta", 0) or 0
        if delta == 0:
            return
        steps = -int(delta / 120) if abs(delta) >= 120 else (-1 if delta > 0 else 1)
        try:
            self.canvas.yview_scroll(steps * 2, "units")
            self._clamp_yview()
        except tk.TclError:
            pass

    def scroll_to_top(self):
        try:
            self.canvas.yview_moveto(0.0)
        except tk.TclError:
            pass

    def scroll_to_widget(self, widget, margin=16):
        """滚动视口使位于 self.inner 内的目标控件完整可见（键盘 Tab 导航时自动跟随）。"""
        if not self._scrollable or self._content_h <= self._view_h or widget is None:
            return
        try:
            if not self.winfo_exists() or not self.canvas.winfo_exists() or not self.inner.winfo_exists():
                return
            if not widget.winfo_exists() or not widget.winfo_ismapped():
                return
            wy = widget.winfo_rooty() - self.inner.winfo_rooty()
            wh = max(1, widget.winfo_height())
            first, last = self.canvas.yview()
            view_top = first * self._content_h
            view_bot = last * self._content_h
            pad = px(margin)
            if wy - pad < view_top:
                new_top = max(0.0, wy - pad)
            elif wy + wh + pad > view_bot:
                new_top = max(0.0, wy + wh + pad - self._view_h)
            else:
                return
            frac = max(0.0, min(self._max_top_frac(), float(new_top) / float(self._content_h)))
            self.canvas.yview_moveto(frac)
            f, l = self.canvas.yview()
            self.scrollbar.set(f, l)
        except tk.TclError:
            pass

    def _on_map(self, _event=None):
        self._last_layout = None
        self.sync()

    def _schedule_sync(self, _event=None):
        if self._sync_pending:
            return
        self._sync_pending = True
        try:
            self.after_idle(self.sync)
        except tk.TclError:
            self._sync_pending = False

    def sync(self, _event=None):
        self._sync_pending = False
        try:
            if not self.winfo_exists() or not self.canvas.winfo_exists() or not self.inner.winfo_exists():
                return
            cw = self.canvas.winfo_width()
            ch = self.canvas.winfo_height()
            if cw <= 1:
                return
            border_px = 2 if self._border else 0
            inner_w = max(1, cw - border_px - self._pad_right)

            req_h = self.inner.winfo_reqheight()
            if self._fit_child_height:
                child_max = max((c.winfo_reqheight() for c in self.inner.winfo_children()), default=0)
                req_h = max(req_h, child_max)

            view_h = max(1, ch - border_px) if ch > 1 else 1
            self._view_h = view_h

            if ch > 1 and req_h <= view_h + 1:
                self._scrollable = False
                target_h = view_h
            else:
                target_h = max(1, req_h)
                self._scrollable = ch > 1 and target_h > view_h + 1
            self._content_h = target_h

            layout_sig = (inner_w, target_h if self._fill_viewport else None, target_h, self._scrollable)
            if layout_sig != self._last_layout:
                self._last_layout = layout_sig
                self.canvas.itemconfigure(self._win_id, width=inner_w)
                if self._fill_viewport:
                    self.canvas.itemconfigure(self._win_id, height=target_h)
                self.canvas.configure(scrollregion=(0, 0, inner_w, target_h))

            if not self._scrollable:
                self.canvas.yview_moveto(0.0)
                self.scrollbar.set(0.0, 1.0)
            else:
                self._clamp_yview()
                f, l = self.canvas.yview()
                self.scrollbar.set(f, l)
        except tk.TclError:
            pass


def make_keyboard_activatable(
    widget,
    command,
    on_focus_in=None,
    on_focus_out=None,
    highlight_color=ACCENT,
    unfocused_color=None,
):
    """让自定义可点击控件（如 Label 链接/徽章/关闭图标）支持 Tab 聚焦与回车/空格激活。"""
    try:
        cfg = {"takefocus": 1, "highlightthickness": 1, "highlightcolor": highlight_color}
        if unfocused_color is not None:
            cfg["highlightbackground"] = unfocused_color
        widget.configure(**cfg)
    except tk.TclError:
        pass

    def _activate(_event=None):
        if callable(command):
            command()
        return "break"

    widget.bind("<Return>", _activate, add="+")
    widget.bind("<KP_Enter>", _activate, add="+")
    widget.bind("<space>", _activate, add="+")
    if callable(on_focus_in):
        widget.bind("<FocusIn>", lambda e: on_focus_in(e), add="+")
    if callable(on_focus_out):
        widget.bind("<FocusOut>", lambda e: on_focus_out(e), add="+")
    return widget


def _install_keyboard_class_bindings(root):
    """在 Tk root 上安装一次控件类级别的键盘导航增强绑定。"""
    if root is None or getattr(root, "_vrc_kb_class_installed", False):
        return
    root._vrc_kb_class_installed = True

    # 1. TButton: 回车键与空格键同样触发按钮
    def _btn_return(event):
        w = event.widget
        try:
            if "disabled" not in w.state():
                w.invoke()
                return "break"
        except tk.TclError:
            pass

    root.bind_class("TButton", "<Return>", _btn_return, add="+")
    root.bind_class("TButton", "<KP_Enter>", _btn_return, add="+")

    # 2. TCombobox: 只读下拉框按空格展开选项列表
    def _combo_space(event):
        w = event.widget
        try:
            st = w.state()
            if "readonly" in st and "disabled" not in st:
                w.tk.call("ttk::combobox::Post", str(w))
                return "break"
        except tk.TclError:
            pass

    root.bind_class("TCombobox", "<Key-space>", _combo_space, add="+")

    # 3. Treeview: 聚焦时确保有活动项以支持上下键；selectmode="none" 时支持方向键/翻页键滚动
    def _tree_ensure_focus(w):
        try:
            if str(w.cget("selectmode")) == "none":
                return False
            cur = w.focus()
            if cur and w.exists(cur):
                return True
            sel = w.selection()
            target = sel[0] if sel else ""
            if not target:
                children = w.get_children()
                if children:
                    target = children[0]
            if target:
                w.focus(target)
                if not sel:
                    w.selection_set(target)
                w.see(target)
                return True
        except tk.TclError:
            pass
        return False

    def _tree_focus_in(event):
        _tree_ensure_focus(event.widget)

    def _tree_scroll_key(event, delta, unit):
        w = event.widget
        try:
            if str(w.cget("selectmode")) != "none":
                _tree_ensure_focus(w)
                return None
            if unit == "moveto":
                w.yview_moveto(delta)
            else:
                w.yview_scroll(delta, unit)
            return "break"
        except tk.TclError:
            pass

    root.bind_class("Treeview", "<FocusIn>", _tree_focus_in, add="+")
    root.bind_class("Treeview", "<Key-Up>", lambda e: _tree_scroll_key(e, -1, "units"), add="+")
    root.bind_class("Treeview", "<Key-Down>", lambda e: _tree_scroll_key(e, 1, "units"), add="+")
    root.bind_class("Treeview", "<Key-Prior>", lambda e: _tree_scroll_key(e, -1, "pages"), add="+")
    root.bind_class("Treeview", "<Key-Next>", lambda e: _tree_scroll_key(e, 1, "pages"), add="+")
    root.bind_class("Treeview", "<Key-Home>", lambda e: _tree_scroll_key(e, 0.0, "moveto"), add="+")
    root.bind_class("Treeview", "<Key-End>", lambda e: _tree_scroll_key(e, 1.0, "moveto"), add="+")

    # 4. Listbox: Tab 聚焦时自动激活并选中首项（若尚无选中）
    def _listbox_focus_in(event):
        w = event.widget
        try:
            if str(w.cget("state")) == "disabled":
                return
            if w.size() > 0 and not w.curselection():
                w.selection_set(0)
                w.activate(0)
                w.see(0)
        except tk.TclError:
            pass

    root.bind_class("Listbox", "<FocusIn>", _listbox_focus_in, add="+")

    # 5. Text: Tab / Shift+Tab 跳出文本框而不是插入制表符卡死焦点
    def _text_tab_next(event):
        w = event.widget
        try:
            nxt = w.tk_focusNext()
            if nxt is not None:
                nxt.focus_set()
        except tk.TclError:
            pass
        return "break"

    def _text_tab_prev(event):
        w = event.widget
        try:
            prv = w.tk_focusPrev()
            if prv is not None:
                prv.focus_set()
        except tk.TclError:
            pass
        return "break"

    root.bind_class("Text", "<Tab>", _text_tab_next)
    root.bind_class("Text", "<Shift-Tab>", _text_tab_prev)
    try:
        root.bind_class("Text", "<ISO_Left_Tab>", _text_tab_prev)
    except tk.TclError:
        pass


def enable_keyboard_navigation(top):
    """在顶层窗口上启用完整的键盘导航支持（Tab 顺序、焦点自动滚动、标准控件快捷键）。"""
    if top is None:
        return
    try:
        root = top._root()
    except Exception:
        root = tk._default_root
    _install_keyboard_class_bindings(root)

    if getattr(top, "_vrc_kb_nav_installed", False):
        return
    top._vrc_kb_nav_installed = True

    def _on_focus_in(event):
        target = event.widget
        if target is None or target is top:
            return
        w = getattr(target, "master", None)
        while w is not None:
            if isinstance(w, ScrollableFrame):
                w.scroll_to_widget(target)
            if w is top:
                break
            w = getattr(w, "master", None)

    top.bind("<FocusIn>", _on_focus_in, add="+")


def _win32_top_hwnd(win):
    """获取 Tk Toplevel 在 Windows 下的实际外框 HWND。"""
    if sys.platform != "win32" or not hasattr(ctypes, "windll"):
        return 0
    try:
        wid = int(win.winfo_id())
        parent_hwnd = int(ctypes.windll.user32.GetParent(wid))
        return parent_hwnd or wid
    except Exception:
        return 0


def make_modal_over_parent(dialog, parent):
    """让对话框仅对所属主窗口模态并居中显示，避免 grab_set() 锁死独立的悬浮窗拖动。"""
    owner = None
    try:
        if parent is not None and parent.winfo_exists():
            cand = parent.winfo_toplevel()
            if cand is not dialog and cand.winfo_class() == "Toplevel":
                try:
                    if cand.state() != "withdrawn":
                        owner = cand
                except tk.TclError:
                    pass
    except tk.TclError:
        owner = None

    if owner is not None:
        try:
            dialog.transient(owner)
        except tk.TclError:
            pass
        try:
            dialog.update_idletasks()
            ow = owner.winfo_width()
            oh = owner.winfo_height()
            ox = owner.winfo_rootx()
            oy = owner.winfo_rooty()
            sw = dialog.winfo_screenwidth()
            sh = dialog.winfo_screenheight()
            dw = max(dialog.winfo_width(), dialog.winfo_reqwidth())
            dh = max(dialog.winfo_height(), dialog.winfo_reqheight())
            if ow > 50 and oh > 50 and 0 <= ox < sw and 0 <= oy < sh:
                x = max(0, min(sw - dw, ox + (ow - dw) // 2))
                y = max(0, min(sh - dh, oy + (oh - dh) // 2))
                dialog.geometry("+%d+%d" % (x, y))
        except tk.TclError:
            pass

    # Windows 下仅禁用所属父窗口（原生模态机制），不调用应用级 grab_set()，
    # 从而确保独立的悬浮窗仍可自由拖动/折叠/右键操作。
    hwnd_owner = _win32_top_hwnd(owner) if owner is not None else 0
    if hwnd_owner:
        user32 = ctypes.windll.user32
        state = {"released": False}
        prev_cnt = int(getattr(owner, "_modal_disable_count", 0) or 0)
        owner._modal_disable_count = prev_cnt + 1
        try:
            user32.EnableWindow(hwnd_owner, False)
        except Exception:
            pass

        def _release(event=None):
            if event is not None and event.widget is not dialog:
                return
            if state["released"]:
                return
            state["released"] = True
            try:
                cur_cnt = max(0, int(getattr(owner, "_modal_disable_count", 1) or 1) - 1)
                owner._modal_disable_count = cur_cnt
                if cur_cnt == 0 and owner.winfo_exists():
                    user32.EnableWindow(hwnd_owner, True)
                    owner.lift()
            except Exception:
                try:
                    user32.EnableWindow(hwnd_owner, True)
                except Exception:
                    pass

        dialog.bind("<Destroy>", _release, add="+")

    try:
        dialog.lift()
        dialog.focus_set()
    except tk.TclError:
        pass
