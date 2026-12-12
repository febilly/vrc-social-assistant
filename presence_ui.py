"""「状态切换」与「提醒」顶层主面板选项卡及复用组件。

结构：
- ConditionListEditor：可复用的 14 种触发条件编辑器（带实时绿 ✓ / 红 ✕ 刷新）
- SensorStatusStrip：可复用的运行状态指示条（VRChat / OSC / 说话检测 / 可选 Cookie）与告警区
- _EngineRuleTab：基于 PresenceEngine 的规则选项卡基类（防抖写回 + 定时轮询 + 销毁清理）
- PresenceTab：「状态切换」顶层选项卡（状态灯总览 + 状态规则 / 切换记录）
- ReminderTab：「提醒」顶层选项卡（提醒总开关 + 提醒规则列表与条件编辑）
"""
import copy
import json
import time
import tkinter as tk
from tkinter import ttk, filedialog

import theme
import i18n
from i18n import t
from theme import BG, BG_ALT, BG_CARD, BG_INPUT, BORDER, FG, FG_DIM, ACCENT, OK, WARN, ERR
from overlay import short_text
from presence_rules import (
    CONDITION_REGISTRY,
    INSTANCE_TYPES,
    STATUS_COLORS,
    STATUS_KEEP,
    VALID_TARGET_STATUSES,
    condition_category,
    condition_label,
    instance_type_label,
    list_condition_specs,
    load_presence_rules_payload,
    new_condition,
    new_presence_rule_id,
    normalize_reminder_rules,
    normalize_status_rules,
    reminder_rule_signature,
    reminder_rules_payload,
    status_label,
    status_rule_signature,
    status_rules_payload,
    status_short_label,
    summarize_condition,
    weekday_short_name,
)

WRITEBACK_DEBOUNCE_MS = 280
OP_DISPLAY_LIST = ["≥", ">", "=", "≤", "<"]
OP_FROM_DISPLAY = {"≥": ">=", ">": ">", "=": "=", "≤": "<=", "<": "<"}
OP_TO_DISPLAY = {v: k for k, v in OP_FROM_DISPLAY.items()}

STATUS_VALUES = list(VALID_TARGET_STATUSES)


def _status_display_list():
    return [status_label(s) for s in STATUS_VALUES]


def _status_from_display(display_text):
    for s in STATUS_VALUES:
        if status_label(s) == display_text:
            return s
    return "join me"


def _instance_display_list():
    return [instance_type_label(it) for it in INSTANCE_TYPES]


def _instance_from_display(display_text):
    for it in INSTANCE_TYPES:
        if instance_type_label(it) == display_text:
            return it
    return "public"


_btn = theme.btn


def _fmt_duration(seconds):
    if seconds is None:
        return "-"
    sec = max(0, int(seconds))
    if sec < 60:
        return t("presence.dur.sec", sec=sec)
    m, s = divmod(sec, 60)
    if m < 60:
        return t("presence.dur.min_sec", m=m, s=s)
    h, m = divmod(m, 60)
    return t("presence.dur.hour_min", h=h, m=m)


def _fmt_age(age):
    if age is None:
        return t("presence.age.none")
    sec = max(0, int(age))
    if sec < 60:
        return t("presence.age.sec", sec=sec)
    m, s = divmod(sec, 60)
    return t("presence.age.min_sec", m=m, s=s)


class ConditionListEditor(ttk.Frame):
    """可复用的条件列表编辑器，支持所有 14 种条件与实时绿 ✓ / 红 ✕ 状态更新。"""

    def __init__(self, parent, config, matcher=None, get_api=None, on_change=None):
        super().__init__(parent)
        self.config = config
        self.matcher = matcher
        self.get_api = get_api or (lambda: None)
        self.on_change = on_change
        self._conditions = []
        self._row_widgets = []    # [{"status_lbl": Label, ...}, ...]
        self._radar_choices = []  # [(rule_id, display_label), ...]

        # 顶部添加条件栏
        bar = ttk.Frame(self)
        bar.pack(fill="x", pady=(0, 4))
        ttk.Label(bar, text=t("presence.cond_ui.header"), style="Head.TLabel").pack(side="left")

        specs = list_condition_specs()
        self._spec_labels = [
            "[%s] %s" % (condition_category(s["type"]), condition_label(s["type"]))
            for s in specs
        ]
        self._label_to_type = {lbl: s["type"] for lbl, s in zip(self._spec_labels, specs)}

        add_box = ttk.Frame(bar)
        add_box.pack(side="right")
        self._add_var = tk.StringVar(value=self._spec_labels[0] if self._spec_labels else "")
        self._add_combo = ttk.Combobox(
            add_box, textvariable=self._add_var, values=self._spec_labels,
            state="readonly", width=theme.combo_width(self._spec_labels, add_box, min_w=20, max_w=38),
        )
        self._add_combo.pack(side="left")
        _btn(add_box, t("presence.cond_ui.add_btn"), self._add_condition).pack(side="left", padx=(6, 0))

        # 条件列表滚动容器
        self._scroll_box = theme.ScrollableFrame(
            self, bg=BG_ALT, inner_bg=BG_ALT, border=True, canvas_height=theme.px(140), pad_right=0,
        )
        self._scroll_box.pack(fill="both", expand=True)
        self.canvas = self._scroll_box.canvas
        self.inner = self._scroll_box.inner

    def set_conditions(self, conditions):
        self._conditions = [copy.deepcopy(c) for c in (conditions or [])]
        self._rebuild_rows()

    def get_conditions(self):
        return [copy.deepcopy(c) for c in self._conditions]

    def refresh_radar_choices(self):
        choices = [("", t("presence.sum.any_radar_rule"))]
        for r in (self.config.rules or []):
            if isinstance(r, dict) and r.get("id"):
                choices.append((r["id"], "%s (%s)" % (short_text(r.get("name", ""), 14), r["id"][:10])))
        self._radar_choices = choices

    def _emit_change(self, immediate=False):
        if self.on_change:
            self.on_change(immediate=immediate)

    def _add_condition(self):
        ctype = self._label_to_type.get(self._add_var.get())
        if not ctype:
            return
        self._conditions.append(new_condition(ctype))
        self._rebuild_rows()
        self._emit_change(immediate=True)

    def _remove_condition(self, idx):
        if 0 <= idx < len(self._conditions):
            del self._conditions[idx]
            self._rebuild_rows()
            self._emit_change(immediate=True)

    def _rebuild_rows(self):
        self.refresh_radar_choices()
        for w in self.inner.winfo_children():
            w.destroy()
        self._row_widgets.clear()

        if not self._conditions:
            tk.Label(
                self.inner, text=t("presence.cond_ui.empty"),
                bg=BG_ALT, fg=FG_DIM, font=(theme.FONT, 9), pady=12,
            ).pack(fill="x")
            return

        for idx, cond in enumerate(self._conditions):
            card = tk.Frame(self.inner, bg=BG_CARD, highlightthickness=1, highlightbackground=BORDER)
            card.pack(fill="x", padx=4, pady=3)

            # 左侧实时命中指示（绿 ✓ / 红 ✕ + 当前值）
            status_lbl = tk.Label(
                card, text=t("presence.cond_ui.evaluating"), bg=BG_CARD, fg=FG_DIM,
                font=(theme.FONT, 9, "bold"), width=16, anchor="w", padx=6,
            )
            status_lbl.pack(side="left", pady=4)

            # 右侧移除按钮
            del_btn = _btn(card, t("common.remove"), lambda i=idx: self._remove_condition(i))
            del_btn.pack(side="right", padx=6, pady=3)

            # 中间参数控件
            body = tk.Frame(card, bg=BG_CARD)
            body.pack(side="left", fill="x", expand=True, pady=3)
            self._build_cond_inputs(body, idx, cond)
            self._row_widgets.append({"status_lbl": status_lbl})

    def update_live_eval(self, cond_evals):
        """原地刷新每条条件的绿 ✓ / 红 ✕ 实时值，不重建控件以免丢失焦点。"""
        for idx, info in enumerate(self._row_widgets):
            lbl = info["status_lbl"]
            if not cond_evals or idx >= len(cond_evals):
                lbl.config(text=t("presence.cond_ui.not_evaluated"), fg=FG_DIM)
                continue
            ok, disp = cond_evals[idx]
            prefix = "✓" if ok else "✕"
            color = OK if ok else ERR
            text = "%s %s" % (prefix, short_text(str(disp or ""), 15))
            lbl.config(text=text, fg=color)

    def _lbl(self, parent, text):
        return tk.Label(parent, text=text, bg=BG_CARD, fg=FG, font=(theme.FONT, 9))

    def _dim(self, parent, text):
        return tk.Label(parent, text=text, bg=BG_CARD, fg=FG_DIM, font=(theme.FONT, 9))

    def _op_combo(self, parent, cond, key="operator"):
        var = tk.StringVar(value=OP_TO_DISPLAY.get(cond.get(key, ">="), "≥"))
        cb = ttk.Combobox(parent, textvariable=var, values=OP_DISPLAY_LIST, width=3, state="readonly")

        def on_sel(*_):
            cond[key] = OP_FROM_DISPLAY.get(var.get(), ">=")
            self._emit_change(immediate=True)

        var.trace_add("write", on_sel)
        return cb

    def _num_entry(self, parent, cond, key, default, is_float=False, width=6):
        var = tk.StringVar(value=str(cond.get(key, default)))
        ent = ttk.Entry(parent, textvariable=var, width=width)

        def on_edit(*_):
            raw = var.get().strip()
            try:
                val = float(raw) if is_float else int(raw)
                cond[key] = max(0, val)
                self._emit_change(immediate=False)
            except ValueError:
                pass

        var.trace_add("write", on_edit)
        return ent

    def _build_cond_inputs(self, parent, idx, cond):
        ctype = cond.get("type", "")

        if ctype == "speech_idle":
            self._lbl(parent, t("presence.cond_ui.speech_idle")).pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "minutes", 10, is_float=True).pack(side="left")
            self._dim(parent, t("presence.cond_ui.unit_min")).pack(side="left", padx=(4, 0))

        elif ctype == "speech_recent":
            self._lbl(parent, t("presence.cond_ui.speech_recent_pre")).pack(side="left")
            self._num_entry(parent, cond, "minutes", 3, is_float=True, width=5).pack(side="left", padx=3)
            self._lbl(parent, t("presence.cond_ui.speech_recent_mid")).pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "seconds", 5, is_float=True, width=5).pack(side="left")
            self._dim(parent, t("presence.cond_ui.unit_sec")).pack(side="left", padx=(4, 0))

        elif ctype in ("afk", "mute_self", "osc_online"):
            titles = {
                "afk": (t("presence.cond_ui.afk"), t("common.yes"), t("common.no")),
                "mute_self": (t("presence.cond_ui.mute_self"), t("common.yes"), t("common.no")),
                "osc_online": (t("presence.cond_ui.osc_online"), t("common.online"), t("common.offline")),
            }
            label_txt, t_lbl, f_lbl = titles[ctype]
            self._lbl(parent, label_txt).pack(side="left")
            var = tk.StringVar(value=t_lbl if bool(cond.get("value", True)) else f_lbl)
            cb = ttk.Combobox(
                parent, textvariable=var, values=[t_lbl, f_lbl],
                width=theme.combo_width([t_lbl, f_lbl], parent, min_w=6, max_w=16),
                state="readonly",
            )
            cb.pack(side="left", padx=6)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("value", var.get() == t_lbl),
                self._emit_change(immediate=True),
            ))

        elif ctype == "players_count":
            self._lbl(parent, t("presence.cond_ui.players_count")).pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "value", 2, is_float=False).pack(side="left")
            unit_p = t("presence.cond_ui.unit_players")
            if unit_p:
                self._dim(parent, unit_p).pack(side="left", padx=(4, 0))

        elif ctype == "instance_type":
            self._lbl(parent, t("presence.cond_ui.instance_type")).pack(side="left")
            cur_val = str(cond.get("value", "public"))
            var = tk.StringVar(value=instance_type_label(cur_val))
            inst_vals = _instance_display_list()
            cb = ttk.Combobox(
                parent, textvariable=var, values=inst_vals,
                width=theme.combo_width(inst_vals, parent, min_w=12, max_w=24),
                state="readonly",
            )
            cb.pack(side="left", padx=6)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("value", _instance_from_display(var.get())),
                self._emit_change(immediate=True),
            ))

        elif ctype == "world_name_contains":
            self._lbl(parent, t("presence.cond_ui.world_name")).pack(side="left")
            var = tk.StringVar(value=str(cond.get("keyword", "")))
            ttk.Entry(parent, textvariable=var, width=20).pack(side="left", padx=6, fill="x", expand=True)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("keyword", var.get()),
                self._emit_change(immediate=False),
            ))

        elif ctype == "room_duration":
            self._lbl(parent, t("presence.cond_ui.room_duration")).pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "minutes", 5, is_float=True).pack(side="left")
            self._dim(parent, t("presence.cond_ui.unit_min")).pack(side="left", padx=(4, 0))

        elif ctype == "friends_in_room":
            self._lbl(parent, t("presence.cond_ui.friends_in_room")).pack(side="left")
            self._op_combo(parent, cond).pack(side="left", padx=4)
            self._num_entry(parent, cond, "value", 1, is_float=False).pack(side="left")
            unit_f = t("presence.cond_ui.unit_friends")
            if unit_f:
                self._dim(parent, unit_f).pack(side="left", padx=(4, 0))

        elif ctype == "specific_users_in_room":
            # 分两行布局：首行放条件与操作按钮，次行展示已选名单（自动换行），避免长名单把按钮挤出可视区
            top_row = tk.Frame(parent, bg=BG_CARD)
            top_row.pack(fill="x")
            self._lbl(top_row, t("presence.cond_ui.specific_users")).pack(side="left")
            any_lbl = t("presence.cond_ui.specific_any")
            all_lbl = t("presence.cond_ui.specific_all")
            mode_var = tk.StringVar(value=all_lbl if cond.get("mode") == "all" else any_lbl)
            cb = ttk.Combobox(
                top_row, textvariable=mode_var, values=[any_lbl, all_lbl],
                width=theme.combo_width([any_lbl, all_lbl], top_row, min_w=8, max_w=18),
                state="readonly",
            )
            cb.pack(side="left", padx=4)
            mode_var.trace_add("write", lambda *_: (
                cond.__setitem__("mode", "all" if mode_var.get() == all_lbl else "any"),
                self._emit_change(immediate=True),
            ))

            users_lbl = tk.Label(parent, text="", bg=BG_CARD, fg=FG_DIM, font=(theme.FONT, 9),
                                 anchor="w", justify="left")

            def sync_users_lbl():
                ulist = cond.get("users") or []
                if not ulist:
                    users_lbl.config(text=t("presence.cond_ui.specific_none"))
                else:
                    names = [u.get("name") or u.get("user_id", "?") for u in ulist[:2]]
                    tail = t("presence.cond_ui.specific_more", count=len(ulist)) if len(ulist) > 2 else ""
                    users_lbl.config(text=i18n.list_sep().join(names) + tail)

            def pick_user():
                from user_search_dialog import UserSearchDialog

                def on_pick(user):
                    uid = user.get("id", "")
                    if not uid:
                        return
                    ulist = list(cond.get("users") or [])
                    if not any(u.get("user_id") == uid for u in ulist):
                        ulist.append({"user_id": uid, "name": user.get("displayName", "")})
                        cond["users"] = ulist
                        sync_users_lbl()
                        self._emit_change(immediate=True)

                UserSearchDialog(self, self.get_api, on_pick, title=t("presence.cond_ui.specific_dialog"))

            def clear_users():
                cond["users"] = []
                sync_users_lbl()
                self._emit_change(immediate=True)

            _btn(top_row, t("common.search_add"), pick_user).pack(side="left", padx=(4, 2))
            _btn(top_row, t("common.clear"), clear_users).pack(side="left")

            users_lbl.pack(fill="x", anchor="w", pady=(2, 0))
            theme.bind_wraplength(users_lbl, parent, pad=12, min_w=100)
            sync_users_lbl()

        elif ctype == "radar_matches_count":
            self._lbl(parent, t("presence.cond_ui.radar_rule")).pack(side="left")
            id_to_lbl = dict(self._radar_choices)
            lbl_to_id = {lbl: rid for rid, lbl in self._radar_choices}
            cur_rid = str(cond.get("rule_id") or "")
            cur_lbl = id_to_lbl.get(cur_rid, t("presence.sum.any_radar_rule") if not cur_rid else cur_rid)
            var = tk.StringVar(value=cur_lbl)
            radar_vals = [lbl for _, lbl in self._radar_choices]
            cb = ttk.Combobox(
                parent, textvariable=var, values=radar_vals,
                width=theme.combo_width(radar_vals, parent, min_w=16, max_w=26),
                state="readonly",
            )
            cb.pack(side="left", padx=4)
            var.trace_add("write", lambda *_: (
                cond.__setitem__("rule_id", lbl_to_id.get(var.get(), "")),
                self._emit_change(immediate=True),
            ))
            self._op_combo(parent, cond).pack(side="left", padx=2)
            self._num_entry(parent, cond, "value", 1, is_float=False, width=4).pack(side="left")
            unit_p = t("presence.cond_ui.unit_players")
            if unit_p:
                self._dim(parent, unit_p).pack(side="left", padx=(3, 0))

        elif ctype == "time_range":
            self._lbl(parent, t("presence.cond_ui.time_range")).pack(side="left")
            s_var = tk.StringVar(value=str(cond.get("start", "22:00")))
            e_var = tk.StringVar(value=str(cond.get("end", "06:00")))
            ttk.Entry(parent, textvariable=s_var, width=6).pack(side="left", padx=4)
            self._dim(parent, "~").pack(side="left")
            ttk.Entry(parent, textvariable=e_var, width=6).pack(side="left", padx=4)
            s_var.trace_add("write", lambda *_: (
                cond.__setitem__("start", s_var.get().strip()),
                self._emit_change(immediate=False),
            ))
            e_var.trace_add("write", lambda *_: (
                cond.__setitem__("end", e_var.get().strip()),
                self._emit_change(immediate=False),
            ))

        elif ctype == "weekdays":
            self._lbl(parent, t("presence.cond_ui.weekdays")).pack(side="left", padx=(0, 4))
            selected = set(cond.get("days") or [])
            day_vars = {}
            for d_idx in range(7):
                dv = tk.BooleanVar(value=d_idx in selected)
                day_vars[d_idx] = dv

                def on_day():
                    cond["days"] = [i for i in range(7) if day_vars[i].get()]
                    self._emit_change(immediate=True)

                ttk.Checkbutton(parent, text=weekday_short_name(d_idx), variable=dv,
                                command=on_day).pack(side="left", padx=(0, 6))

        else:
            self._lbl(parent, summarize_condition(cond)).pack(side="left")


class SensorStatusStrip(ttk.Frame):
    """可复用的运行状态指示条（VRChat / OSC / 说话检测 / 可选 Cookie）与右侧告警文本。"""

    def __init__(self, parent, keys=("vrc", "osc", "voice")):
        super().__init__(parent)
        self._keys = tuple(keys)
        self._pills = {}
        self.detail_text = ""
        self._feedback_until = 0.0

        self._pills_row = ttk.Frame(self)
        self._pills_row.pack(fill="x")

        dot_sz = theme.px(8)
        for key in self._keys:
            pill = ttk.Frame(self._pills_row)
            pill.pack(side="left", padx=(0, 14))
            c = tk.Canvas(pill, width=dot_sz, height=dot_sz, bg=BG, highlightthickness=0)
            c.pack(side="left", padx=(0, 4))
            lbl = ttk.Label(pill, text="", style="Dim.TLabel")
            lbl.pack(side="left")
            self._pills[key] = (c, lbl)
            for w in (pill, c, lbl):
                theme.add_tooltip(w, lambda: self.detail_text)

        self.warn_lbl = ttk.Label(self, text="", foreground=WARN, justify="left", anchor="w")
        theme.bind_wraplength(self.warn_lbl, self, pad=8)

    def _set_warn(self, text, color=WARN):
        txt = str(text or "")
        self.warn_lbl.config(text=txt, foreground=color)
        if txt:
            if not self.warn_lbl.winfo_ismapped():
                self.warn_lbl.pack(fill="x", pady=(4, 0))
        else:
            if self.warn_lbl.winfo_ismapped():
                self.warn_lbl.pack_forget()

    def _set_pill(self, key, text, color):
        entry = self._pills.get(key)
        if not entry:
            return
        c, lbl = entry
        c.delete("all")
        d = theme.px(8) - 1
        c.create_oval(0, 0, d, d, fill=color, outline="")
        lbl.config(text=text)

    def show_feedback(self, text, color=OK, duration=4.0):
        self._feedback_until = time.monotonic() + float(duration)
        self._set_warn(text, color)

    def refresh(self, st, include_pause=False, include_cookie=False):
        osc = st.get("osc") or {}
        gray = "#5c6066"
        vrc_on = bool(st.get("vrc_running"))
        self._set_pill("vrc", "VRChat", OK if vrc_on else gray)

        if not vrc_on:
            osc_str, osc_color = t("presence.sensor.waiting_game"), gray
        elif osc.get("osc_online"):
            osc_str, osc_color = t("presence.sensor.online_age", age=_fmt_age(osc.get("last_message_age"))), OK
        else:
            osc_str, osc_color = t("presence.sensor.no_msg"), WARN
        self._set_pill("osc", "OSC", osc_color)

        if osc.get("is_speaking"):
            self._set_pill("voice", t("presence.sensor.speaking"), OK)
        elif osc.get("voice_received"):
            self._set_pill("voice", t("presence.sensor.silent_for", dur=_fmt_duration(osc.get("idle_seconds", 0))), OK)
        else:
            self._set_pill("voice", t("presence.sensor.voice_detect"), WARN if vrc_on else gray)

        cookie = st.get("cookie_valid")
        if "cookie" in self._pills:
            self._set_pill("cookie", "Cookie", OK if cookie is True else (gray if cookie is None else WARN))

        mute_val = osc.get("mute_self")
        afk_val = osc.get("afk")
        mute_str = t("common.unknown") if mute_val is None else (t("common.yes") if mute_val else t("common.no"))
        afk_str = t("common.unknown") if afk_val is None else (t("common.yes") if afk_val else t("common.no"))
        idle_disp = _fmt_duration(osc.get("idle_seconds", 0)) if osc.get("voice_received") else t("presence.eval.no_voice")
        ages = osc.get("param_ages") or {}

        head_parts = [
            "VRChat: %s" % (t("presence.sensor.running") if vrc_on else t("presence.sensor.not_running")),
            "OSC: %s" % osc_str,
        ]
        if include_cookie:
            api_str = (
                t("presence.sensor.cookie_ok")
                if cookie is True
                else (t("common.unknown") if cookie is None else t("presence.sensor.cookie_not_ready"))
            )
            head_parts.append("Cookie: %s" % api_str)
        self.detail_text = "\n".join([
            " · ".join(head_parts),
            t(
                "presence.sensor.detail_line2",
                idle=idle_disp,
                speaking=t("presence.sensor.detail_speaking_tag") if osc.get("is_speaking") else "",
                voice=float(osc.get("voice", 0.0)),
            ),
            t("presence.sensor.detail_line3", mute=mute_str, afk=afk_str),
            t(
                "presence.sensor.detail_line4",
                v=_fmt_age(ages.get("Voice")),
                m=_fmt_age(ages.get("MuteSelf")),
                a=_fmt_age(ages.get("AFK")),
            ),
        ])

        # 按优先级显示最相关的告警（临时导入/导出反馈期间不覆盖）
        if include_pause and st.get("manual_override_paused"):
            self._set_warn(t("presence.warn.manual_pause"), WARN)
        elif include_pause and st.get("timed_pause_remaining", 0) > 0:
            self._set_warn(
                t("presence.warn.timed_pause", rem=_fmt_duration(st["timed_pause_remaining"])),
                WARN,
            )
        elif vrc_on and not osc.get("osc_online"):
            self._set_warn(t("presence.warn.no_osc"), WARN)
        elif vrc_on and not osc.get("voice_received"):
            self._set_warn(t("presence.warn.no_voice"), WARN)
        elif include_cookie and st.get("api_error"):
            self._set_warn("⚠ %s" % st["api_error"], ERR)
        elif osc.get("start_error"):
            self._set_warn(t("presence.warn.osc_error", err=osc["start_error"]), ERR)
        elif time.monotonic() >= self._feedback_until:
            self._set_warn("")


class _EngineRuleTab(ttk.Frame):
    """基于 PresenceEngine 的规则选项卡基类：防抖写回、定时刷新与销毁清理。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None, poll_interval_ms=500):
        super().__init__(parent, padding=6)
        self.config = config
        self.engine = engine
        self.matcher = matcher
        self.get_api = get_api or (lambda: None)
        self._poll_interval_ms = int(poll_interval_ms)

        self._loading_globals = False
        self._pending_wb = {}
        self._wb_after = None
        self._poll_after = None
        self._destroyed = False
        self.bind("<Destroy>", self._on_destroy, add="+")

    def _make_more_menu_btn(self, parent, tooltip, items):
        """创建右上角「⋯」更多操作按钮与深色弹出菜单。"""
        menu = tk.Menu(
            self, tearoff=0, bg=BG_CARD, fg=FG,
            activebackground="#34435c", activeforeground=FG, bd=0,
        )
        for label, cmd in items:
            menu.add_command(label=label, command=cmd)
        more_btn = ttk.Button(
            parent, text="⋯", style="Tool.TButton", width=3,
            command=lambda: menu.tk_popup(
                more_btn.winfo_rootx(), more_btn.winfo_rooty() + more_btn.winfo_height()
            ),
        )
        theme.add_tooltip(more_btn, tooltip)
        return more_btn, menu

    def _queue_wb(self, key, fn):
        self._pending_wb[key] = fn
        if self._wb_after:
            self.after_cancel(self._wb_after)
        self._wb_after = self.after(WRITEBACK_DEBOUNCE_MS, self.flush_pending)

    def flush_pending(self):
        if self._wb_after:
            self.after_cancel(self._wb_after)
            self._wb_after = None
        fns = list(self._pending_wb.values())
        self._pending_wb.clear()
        for fn in fns:
            try:
                fn()
            except Exception:
                pass

    def _clear_pending_wb(self):
        if self._wb_after:
            try:
                self.after_cancel(self._wb_after)
            except Exception:
                pass
            self._wb_after = None
        self._pending_wb.clear()

    def _start_polling(self, initial_delay_ms=200):
        self._poll_after = self.after(initial_delay_ms, self._poll)

    def _on_destroy(self, event=None):
        if event is None or event.widget is self:
            self._cancel_afters()

    def _cancel_afters(self):
        self._destroyed = True
        for attr in ("_poll_after", "_wb_after"):
            aid = getattr(self, attr, None)
            if aid:
                try:
                    self.after_cancel(aid)
                except Exception:
                    pass
                setattr(self, attr, None)

    def _poll(self):
        self._poll_after = None
        if self._destroyed:
            return
        try:
            if not self.winfo_exists():
                return
            self.refresh_live()
        except Exception:
            pass
        try:
            if not self._destroyed and self.winfo_exists():
                self._poll_after = self.after(self._poll_interval_ms, self._poll)
        except tk.TclError:
            pass

    def refresh_live(self):
        raise NotImplementedError

    def refresh_radar_rules(self):
        pass

    def reload_from_config(self):
        pass


class PresenceTab(_EngineRuleTab):
    """「状态切换」顶层选项卡：实时状态灯总览 + 状态规则 / 切换记录。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None):
        super().__init__(parent, config, engine, matcher=matcher, get_api=get_api)
        self._selected_status_id = None
        self._last_active_rule_id = None
        self._last_history_len = -1
        self._last_history_head = None

        self._status_cond_editor = None
        self._status_form_rule_id = None

        self._build_live_panel()
        self._build_sub_tabs()
        try:
            self.refresh_live()
        except Exception:
            pass
        self._start_polling()

    # =====================================================================
    # 顶部常驻实时状态面板与状态切换开关
    # =====================================================================

    def _build_live_panel(self):
        """顶部实时面板：一眼看当前状态灯；连接细节收进悬停提示，有问题时才显示警告。"""
        box = ttk.Frame(self, padding=(4, 2, 4, 6))
        box.pack(fill="x")

        # 第 1 行：状态灯 + 目标状态（大字）+ 命中规则（小字）；右侧暂停/恢复 + 更多菜单（右侧控件先 pack 防挤压）
        row0 = ttk.Frame(box)
        row0.pack(fill="x")

        more_btn, self._more_menu = self._make_more_menu_btn(
            row0,
            tooltip=t("presence.ui.more_status_tip"),
            items=[
                (t("presence.ui.export_status"), self._export_status_rules),
                (t("presence.ui.import_status"), self._import_status_rules),
            ],
        )
        more_btn.pack(side="right")

        self.pause_btn = _btn(row0, t("presence.ui.pause_30"), self._on_pause_toggle)
        self.pause_btn.pack(side="right", padx=(0, 6))

        dot_sz = theme.px(12)
        self._dot_size = dot_sz
        self.live_dot = tk.Canvas(row0, width=dot_sz, height=dot_sz, bg=BG, highlightthickness=0)
        self.live_dot.pack(side="left", padx=(0, 8))
        self._draw_dot("#888888")
        self.live_status_lbl = ttk.Label(row0, text=t("presence.ui.initializing"), style="Head.TLabel",
                                         font=(theme.FONT, 13, "bold"))
        self.live_status_lbl.pack(side="left")
        self.live_rule_lbl = ttk.Label(row0, text="", style="Dim.TLabel")
        self.live_rule_lbl.pack(side="left", padx=(10, 0))

        # 第 2 行：连接状态小圆点（VRChat / OSC / 说话检测 / Cookie）+ 警告区
        self.sensor_strip = SensorStatusStrip(box, keys=("vrc", "osc", "voice", "cookie"))
        self.sensor_strip.pack(fill="x", pady=(6, 6))
        self.live_api_warn_lbl = self.sensor_strip.warn_lbl

        # 第 3 行：自动切换总开关与最短切换间隔（说话阈值统一放在「通用设置」）
        row2 = ttk.Frame(box)
        row2.pack(fill="x")
        self.auto_switch_var = tk.BooleanVar(value=self.engine.is_auto_switch_enabled())
        ttk.Checkbutton(row2, text=t("presence.ui.auto_switch"), variable=self.auto_switch_var,
                        command=self._on_auto_switch_toggle).pack(side="left")

        self.interval_var = tk.StringVar(value=str(self.config.get("presence", "min_switch_interval", default=60)))
        ttk.Label(row2, text=t("presence.cond_ui.unit_sec"), style="Dim.TLabel").pack(side="right", padx=(3, 0))
        iv_entry = ttk.Entry(row2, textvariable=self.interval_var, width=5)
        iv_entry.pack(side="right")
        iv_lbl = ttk.Label(row2, text=t("presence.ui.switch_interval"), style="Dim.TLabel")
        iv_lbl.pack(side="right", padx=(0, 4))
        self.interval_var.trace_add("write", lambda *_: self._on_interval_change())
        for w in (iv_entry, iv_lbl):
            theme.add_tooltip(w, t("presence.ui.switch_interval_tip"))

        ttk.Separator(self).pack(fill="x", pady=(0, 6))

    def _draw_dot(self, color):
        self.live_dot.delete("all")
        d = self._dot_size - 1
        self.live_dot.create_oval(0, 0, d, d, fill=color, outline="")

    def live_detail_text(self):
        """连接状态的详细数值（悬停提示里显示的内容）。"""
        return self.sensor_strip.detail_text

    def _on_pause_toggle(self):
        st = self.engine.get_state()
        if st["manual_override_paused"] or st["timed_pause_remaining"] > 0:
            self.engine.resume_auto_switch()
        else:
            self.engine.pause_for(1800)
        self.refresh_live()

    def _on_auto_switch_toggle(self):
        self.engine.set_auto_switch_enabled(bool(self.auto_switch_var.get()))

    def _on_interval_change(self):
        if self._loading_globals:
            return
        try:
            iv = max(0, int(float(self.interval_var.get())))
            self.config.set(iv, "presence", "min_switch_interval", defer=True)
            self.engine.reload_settings()
        except ValueError:
            pass

    # =====================================================================
    # 两个子标签页：状态规则 / 切换记录
    # =====================================================================

    def _build_sub_tabs(self):
        self.sub_notebook = ttk.Notebook(self)
        self.sub_notebook.pack(fill="both", expand=True)

        self.status_rules_frame = ttk.Frame(self.sub_notebook, padding=6)
        self.history_frame = ttk.Frame(self.sub_notebook, padding=6)

        self.sub_notebook.add(self.status_rules_frame, text=" %s " % t("tab.presence.rules"))
        self.sub_notebook.add(self.history_frame, text=" %s " % t("tab.presence.history"))
        self.sub_notebook.bind("<<NotebookTabChanged>>", lambda _e: self.flush_pending())
        self.sub_notebook.enable_traversal()

        self._build_status_rules_tab()
        self._build_history_tab()

    # ---- 状态规则子页 ----

    def _status_rules(self):
        return normalize_status_rules(self.config.get("presence", "status_rules", default=None))

    def _save_status_rules(self, rules, select_id=None):
        norm = normalize_status_rules(rules)
        self.config.set(norm, "presence", "status_rules")
        if select_id:
            self._selected_status_id = select_id
        self._reload_status_tree()
        self.engine.reload_settings()

    def _build_status_rules_tab(self):
        bar = ttk.Frame(self.status_rules_frame)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, t("presence.ui.add_status_rule"), self._add_status_rule).pack(side="left")
        _btn(bar, t("common.copy"), self._copy_status_rule).pack(side="left", padx=(4, 0))
        _btn(bar, t("common.delete"), self._del_status_rule).pack(side="left", padx=(4, 0))
        _btn(bar, t("common.move_up"), lambda: self._move_status_rule(-1)).pack(side="left", padx=(10, 0))
        _btn(bar, t("common.move_down"), lambda: self._move_status_rule(1)).pack(side="left", padx=(4, 0))
        order_tip = ttk.Label(bar, text=t("presence.ui.order_tip_lbl"), style="Dim.TLabel", cursor="question_arrow")
        order_tip.pack(side="right")
        theme.add_tooltip(order_tip, t("presence.ui.order_tip"))

        cols = ("active", "enabled", "name", "status", "hold", "summary")
        tree_wrap = ttk.Frame(self.status_rules_frame)
        tree_wrap.pack(fill="x")
        tree_wrap.columnconfigure(0, weight=1)
        self.status_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=4, selectmode="browse")
        theme.fit_tree_columns(self.status_tree, (
            ("active", t("presence.ui.col.active"), 38, "w", False),
            ("enabled", t("presence.ui.col.enabled"), 46, "w", False),
            ("name", t("presence.ui.col.name"), 120, "w", False),
            ("status", t("presence.ui.col.target"), 104, "w", False),
            ("hold", t("presence.ui.col.hold"), 56, "w", False),
            ("summary", t("presence.ui.col.conds"), 260, "w", True),
        ))
        st_scroll = theme.AutoScrollbar(tree_wrap, orient="vertical", command=self.status_tree.yview)
        self.status_tree.configure(yscrollcommand=st_scroll.set)
        self.status_tree.grid(row=0, column=0, sticky="nsew")
        st_scroll.grid(row=0, column=1, sticky="ns")
        self.status_tree.tag_configure("active_rule", background="#25384d")
        self.status_tree.tag_configure("dim", foreground=FG_DIM)
        self.status_tree.bind("<<TreeviewSelect>>", self._on_select_status_rule)

        self.status_form_holder = ttk.Frame(self.status_rules_frame)
        self.status_form_holder.pack(fill="both", expand=True, pady=(6, 0))

        self._reload_status_tree()
        if self.status_tree.get_children():
            first_iid = self.status_tree.get_children()[0]
            self.status_tree.selection_set(first_iid)
            self.status_tree.focus(first_iid)

    def _status_tree_values(self, rule, active_id):
        is_active = rule.get("id") == active_id
        is_fb = bool(rule.get("is_fallback"))
        conds = rule.get("conditions") or []
        if is_fb:
            cond_summary = t("presence.ui.fallback_cond")
        else:
            r_rules = self.config.rules
            cond_summary = t("common.and_sep").join(
                summarize_condition(c, r_rules) for c in conds
            ) or t("presence.ui.no_cond_hint")
        name = rule.get("name", "") + (t("presence.ui.fallback_suffix") if is_fb else "")
        return (
            "▶" if is_active else "",
            "✓" if rule.get("enabled", True) else "×",
            name,
            status_short_label(rule.get("status", "join me")),
            "%ds" % int(rule.get("hold_seconds", 0)),
            cond_summary,
        )

    def _reload_status_tree(self):
        rules = self._status_rules()
        active_id = self._last_active_rule_id or ""
        sel = self._selected_status_id
        self.status_tree.delete(*self.status_tree.get_children())
        for r in rules:
            tags = []
            if r.get("id") == active_id:
                tags.append("active_rule")
            elif not r.get("enabled", True):
                tags.append("dim")
            self.status_tree.insert("", "end", iid=r["id"], values=self._status_tree_values(r, active_id), tags=tags)
        if sel and sel in self.status_tree.get_children():
            self.status_tree.selection_set(sel)
        elif self.status_tree.get_children():
            self.status_tree.selection_set(self.status_tree.get_children()[0])

    def _on_select_status_rule(self, _=None):
        self.flush_pending()
        sel = self.status_tree.selection()
        if not sel:
            return
        self._selected_status_id = sel[0]
        rule = next((r for r in self._status_rules() if r["id"] == self._selected_status_id), None)
        if rule:
            self._build_status_form(rule)

    def _add_status_rule(self):
        rules = self._status_rules()
        new_r = {
            "id": new_presence_rule_id("srule"),
            "name": t("presence.ui.new_status_rule"),
            "enabled": True,
            "conditions": [{"type": "players_count", "operator": ">=", "value": 2}],
            "status": "ask me",
            "status_text": "",
            "overlay_text": t("presence.ui.new_status_overlay"),
            "hold_seconds": 0,
            "is_fallback": False,
        }
        # 插入在兜底规则之前
        rules.insert(max(0, len(rules) - 1), new_r)
        self._save_status_rules(rules, select_id=new_r["id"])

    def _copy_status_rule(self):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        dup = copy.deepcopy(cur)
        dup["id"] = new_presence_rule_id("srule")
        dup["name"] = cur.get("name", "") + t("common.copy_suffix")
        idx = rules.index(cur)
        rules.insert(idx + 1, dup)
        self._save_status_rules(rules, select_id=dup["id"])

    def _del_status_rule(self):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        rules = [r for r in rules if r["id"] != cur["id"]]
        self._selected_status_id = None
        self._save_status_rules(rules)

    def _move_status_rule(self, delta):
        rules = self._status_rules()
        cur = next((r for r in rules if r["id"] == self._selected_status_id), None)
        if not cur or cur.get("is_fallback"):
            return
        i = rules.index(cur)
        j = i + delta
        # 不允许移动到兜底规则之后
        if 0 <= j < len(rules) - 1:
            rules[i], rules[j] = rules[j], rules[i]
            self._save_status_rules(rules, select_id=cur["id"])

    def _build_status_form(self, rule):
        for w in self.status_form_holder.winfo_children():
            w.destroy()
        form = ttk.Frame(self.status_form_holder)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        rid = rule["id"]
        is_fb = bool(rule.get("is_fallback"))
        self._status_form_rule_id = rid

        # Row 0: 名称 / 目标状态 / 启用
        ttk.Label(form, text=t("presence.ui.lbl.rule_name")).grid(row=0, column=0, sticky="e", padx=(0, 6), pady=3)
        name_var = tk.StringVar(value=rule.get("name", ""))
        ttk.Entry(form, textvariable=name_var, width=14).grid(row=0, column=1, sticky="we", pady=3)

        ttk.Label(form, text=t("presence.ui.lbl.target_status")).grid(row=0, column=2, sticky="e", padx=(10, 6), pady=3)
        st_box = ttk.Frame(form)
        st_box.grid(row=0, column=3, sticky="we", pady=3)
        en_var = tk.BooleanVar(value=bool(rule.get("enabled", True)))
        en_chk = ttk.Checkbutton(st_box, text=t("common.enabled"), variable=en_var,
                                 state="disabled" if is_fb else "normal",
                                 command=lambda: flush_now())
        en_chk.pack(side="right", padx=(8, 0))
        status_vals = _status_display_list()
        status_var = tk.StringVar(value=status_label(rule.get("status", "join me")))
        ttk.Combobox(
            st_box, textvariable=status_var, values=status_vals,
            width=theme.combo_width(status_vals, st_box, min_w=18, max_w=28),
            state="readonly",
        ).pack(side="left", fill="x", expand=True)

        # Row 1: VRChat 状态文字 (32字上限提示) & 悬浮窗文字 + 保持时间
        ttk.Label(form, text=t("presence.ui.lbl.vrc_text")).grid(row=1, column=0, sticky="e", padx=(0, 6), pady=3)
        st_text_box = ttk.Frame(form)
        st_text_box.grid(row=1, column=1, sticky="we", pady=3)
        st_text_var = tk.StringVar(value=rule.get("status_text", ""))
        len_lbl = ttk.Label(st_text_box, text="%d/32" % len(st_text_var.get()), style="Dim.TLabel")
        len_lbl.pack(side="right", padx=(4, 0))
        ttk.Entry(st_text_box, textvariable=st_text_var, width=14).pack(side="left", fill="x", expand=True)

        ttk.Label(form, text=t("presence.ui.lbl.overlay_text")).grid(row=1, column=2, sticky="e", padx=(10, 6), pady=3)
        ov_box = ttk.Frame(form)
        ov_box.grid(row=1, column=3, sticky="we", pady=3)
        hold_var = tk.StringVar(value=str(rule.get("hold_seconds", 0)))
        ttk.Entry(ov_box, textvariable=hold_var, width=5).pack(side="right")
        ttk.Label(ov_box, text=t("presence.ui.lbl.hold_sec")).pack(side="right", padx=(8, 4))
        ov_text_var = tk.StringVar(value=rule.get("overlay_text", ""))
        ttk.Entry(ov_box, textvariable=ov_text_var, width=14).pack(side="left", fill="x", expand=True)

        # Row 2: 占位符提示（随宽自动换行，避免英文/日文截断）
        ph_lbl = ttk.Label(
            form,
            text=t("presence.ui.placeholders"),
            style="Dim.TLabel",
            justify="left",
        )
        ph_lbl.grid(row=2, column=1, columnspan=3, sticky="we", pady=(0, 4))
        theme.bind_wraplength(ph_lbl, form, pad=130)

        cond_editor = None
        if is_fb:
            fb_lbl = ttk.Label(
                form,
                text=t("presence.ui.fallback_note"),
                style="Dim.TLabel",
                justify="left",
            )
            fb_lbl.grid(row=3, column=1, columnspan=3, sticky="we", pady=12)
            theme.bind_wraplength(fb_lbl, form, pad=130)
            self._status_cond_editor = None
        else:
            cond_editor = ConditionListEditor(
                form, self.config, matcher=self.matcher, get_api=self.get_api,
                on_change=lambda immediate=False: flush_now() if immediate else queue(),
            )
            cond_editor.grid(row=3, column=0, columnspan=4, sticky="nsew", pady=(2, 0))
            cond_editor.set_conditions(rule.get("conditions") or [])
            form.rowconfigure(3, weight=1)
            self._status_cond_editor = cond_editor
            rule_eval = self.engine.get_state().get("rule_eval") or {}
            if rid in rule_eval:
                cond_editor.update_live_eval(rule_eval[rid].get("conds"))

        def writeback():
            rules = self._status_rules()
            cur = next((r for r in rules if r["id"] == rid), None)
            if cur is None:
                return
            nm = name_var.get().strip()
            if nm:
                cur["name"] = nm
            if not is_fb:
                cur["enabled"] = bool(en_var.get())
            cur["status"] = _status_from_display(status_var.get())
            try:
                cur["hold_seconds"] = max(0, int(hold_var.get().strip() or 0))
            except ValueError:
                pass
            cur["status_text"] = st_text_var.get()
            cur["overlay_text"] = ov_text_var.get()
            if cond_editor is not None:
                cur["conditions"] = cond_editor.get_conditions()
            self.config.set(normalize_status_rules(rules), "presence", "status_rules", defer=True)
            if self.status_tree.exists(rid):
                tags = ("active_rule",) if rid == self._last_active_rule_id else (() if cur.get("enabled", True) else ("dim",))
                self.status_tree.item(rid, values=self._status_tree_values(cur, self._last_active_rule_id), tags=tags)
            self.engine.reload_settings()

        def update_len(*_):
            txt = st_text_var.get()
            len_lbl.config(text="%d/32" % len(txt), foreground=WARN if len(txt) > 32 else FG_DIM)

        def queue(*_):
            update_len()
            self._queue_wb("status:" + rid, writeback)

        def flush_now(*_):
            update_len()
            self._queue_wb("status:" + rid, writeback)
            self.flush_pending()

        name_var.trace_add("write", queue)
        status_var.trace_add("write", flush_now)
        hold_var.trace_add("write", queue)
        st_text_var.trace_add("write", queue)
        ov_text_var.trace_add("write", queue)
        update_len()

    # ---- 切换记录子页 ----

    def _build_history_tab(self):
        bar = ttk.Frame(self.history_frame)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, t("presence.ui.clear_history"), self._clear_history).pack(side="left")
        self.history_count_lbl = ttk.Label(bar, text=t("presence.ui.history_hint"), style="Dim.TLabel")
        self.history_count_lbl.pack(side="right")

        cols = ("time", "rule", "change", "reason")
        table_frame = ttk.Frame(self.history_frame)
        table_frame.pack(fill="both", expand=True)
        table_frame.rowconfigure(0, weight=1)
        table_frame.columnconfigure(0, weight=1)

        self.history_tree = ttk.Treeview(table_frame, columns=cols, show="headings", selectmode="none")
        theme.fit_tree_columns(self.history_tree, (
            ("time", t("presence.ui.hcol.time"), 76, "w", False),
            ("rule", t("presence.ui.hcol.rule"), 120, "w", False),
            ("change", t("presence.ui.hcol.change"), 210, "w", True),
            ("reason", t("presence.ui.hcol.reason"), 210, "w", True),
        ))
        scroll = theme.AutoScrollbar(table_frame, orient="vertical", command=self.history_tree.yview)
        self.history_tree.configure(yscrollcommand=scroll.set)
        self.history_tree.grid(row=0, column=0, sticky="nsew")
        scroll.grid(row=0, column=1, sticky="ns")

    def _clear_history(self):
        self.engine.clear_history()
        self._refresh_history(force=True)

    def _refresh_history(self, force=False):
        hist = self.engine.get_history()
        head = (hist[0].get("time"), hist[0].get("reason")) if hist else None
        if not force and len(hist) == self._last_history_len and head == self._last_history_head:
            return
        self._last_history_len = len(hist)
        self._last_history_head = head

        self.history_count_lbl.config(text=t("presence.ui.history_count", count=len(hist)))
        self.history_tree.delete(*self.history_tree.get_children())
        for item in hist:
            t_str = time.strftime("%H:%M:%S", time.localtime(item.get("time", time.time())))
            fs = item.get("from_status") or "-"
            ts = item.get("to_status") or "-"
            td = item.get("to_desc") or ""
            change = "%s → %s" % (fs, ts) + (t("presence.ui.history_desc_fmt", desc=short_text(td, 16)) if td else "")
            self.history_tree.insert("", "end", values=(
                t_str,
                item.get("rule") or "-",
                change,
                item.get("reason") or "",
            ))

    # =====================================================================
    # 导入导出 / 刷新 / 同步
    # =====================================================================

    def _export_status_rules(self):
        self.flush_pending()
        path = filedialog.asksaveasfilename(
            parent=self, title=t("presence.ui.export_status_title"), defaultextension=".json",
            initialfile="status-rules-" + time.strftime("%Y%m%d") + ".json",
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        payload = status_rules_payload(self._status_rules())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.sensor_strip.show_feedback(t("presence.ui.exported_status", count=len(payload["status_rules"])), OK)
        except OSError as exc:
            self.sensor_strip.show_feedback(t("settings.radar.export_failed", err=exc), ERR)

    def _import_status_rules(self):
        self.flush_pending()
        path = filedialog.askopenfilename(
            parent=self, title=t("presence.ui.import_status_title"),
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self.sensor_strip.show_feedback(t("settings.radar.import_read_err", err=exc), ERR)
            return

        new_s, _new_r, skipped_invalid = load_presence_rules_payload(data)
        if not new_s:
            self.sensor_strip.show_feedback(t("presence.ui.import_status_empty"), WARN)
            return

        cur_s = self._status_rules()
        s_sigs = {status_rule_signature(r) for r in cur_s}
        s_ids = {r["id"] for r in cur_s}
        s_added, s_dup = 0, 0
        for r in new_s:
            if r.get("is_fallback"):
                continue
            sig = status_rule_signature(r)
            if sig in s_sigs:
                s_dup += 1
                continue
            if r["id"] in s_ids:
                r["id"] = new_presence_rule_id("srule")
            cur_s.insert(max(0, len(cur_s) - 1), r)
            s_sigs.add(sig)
            s_ids.add(r["id"])
            s_added += 1

        if s_added:
            self._save_status_rules(cur_s)
        self.sensor_strip.show_feedback(
            t("presence.ui.imported_status", added=s_added, dup=s_dup, invalid=skipped_invalid),
            OK if s_added else WARN,
        )

    def refresh_radar_rules(self):
        if self._status_cond_editor is not None:
            self._status_cond_editor.refresh_radar_choices()

    def reload_from_config(self):
        """切换配置文件后彻底刷新状态规则列表与编辑表单。"""
        self._clear_pending_wb()
        self._selected_status_id = None

        self._loading_globals = True
        try:
            self.interval_var.set(str(self.config.get("presence", "min_switch_interval", default=60)))
        finally:
            self._loading_globals = False

        self._reload_status_tree()
        s_children = self.status_tree.get_children()
        if s_children:
            self.status_tree.selection_set(s_children[0])
            self._on_select_status_rule()
        else:
            self._status_cond_editor = None
            for w in self.status_form_holder.winfo_children():
                w.destroy()

        self.refresh_radar_rules()
        self.engine.reload_settings()
        self.refresh_live()

    def refresh_live(self):
        st = self.engine.get_state()

        # 同步外部修改过的自动切换开关（如演示脚本或悬浮窗菜单修改）
        self._loading_globals = True
        try:
            if bool(self.auto_switch_var.get()) != bool(st["auto_switch_enabled"]):
                self.auto_switch_var.set(bool(st["auto_switch_enabled"]))
        finally:
            self._loading_globals = False

        # 状态灯 + 目标状态 + 命中规则
        self._draw_dot(st["dot_color"])
        self.live_status_lbl.config(text=st["effective_status_label"] or "-")
        rule_bits = [t("presence.ui.matched_rule", name=st["active_rule_name"] or "-")]
        if st["hold_remaining"] > 0:
            rule_bits.append(t("presence.ui.hold_remaining", sec=round(st["hold_remaining"])))
        if not st["auto_switch_enabled"]:
            rule_bits.append(t("presence.ui.preview_only"))
        self.live_rule_lbl.config(text=" · ".join(rule_bits))

        # 暂停/恢复按钮：自动切换关闭时无意义，置灰
        paused = st["manual_override_paused"] or st["timed_pause_remaining"] > 0
        self.pause_btn.configure(
            text=t("presence.ui.resume") if paused else t("presence.ui.pause_30"),
            style="Accent.TButton" if paused else "Tool.TButton",
            state="normal" if (paused or st["auto_switch_enabled"]) else "disabled",
        )

        # 连接状态与告警
        self.sensor_strip.refresh(st, include_pause=True, include_cookie=True)

        # 刷新状态规则树中的「▶ 当前」标记
        active_id = st["active_rule_id"]
        if active_id != self._last_active_rule_id:
            self._last_active_rule_id = active_id
            for r in self._status_rules():
                rid = r["id"]
                if self.status_tree.exists(rid):
                    tags = ("active_rule",) if rid == active_id else (() if r.get("enabled", True) else ("dim",))
                    self.status_tree.item(rid, values=self._status_tree_values(r, active_id), tags=tags)

        # 原地更新条件行的绿 ✓ / 红 ✕ 实时值
        rule_eval = st.get("rule_eval") or {}
        if self._status_cond_editor is not None and self._status_form_rule_id in rule_eval:
            self._status_cond_editor.update_live_eval(rule_eval[self._status_form_rule_id].get("conds"))

        # 刷新切换记录
        self._refresh_history()


class ReminderTab(_EngineRuleTab):
    """「提醒」顶层选项卡：提醒总开关 + 传感器状态条 + 提醒规则列表与条件编辑器。"""

    def __init__(self, parent, config, engine, matcher=None, get_api=None):
        super().__init__(parent, config, engine, matcher=matcher, get_api=get_api)
        self._selected_reminder_id = None
        self._reminder_cond_editor = None
        self._reminder_form_rule_id = None

        self._build_header_panel()
        self._build_reminder_body()
        try:
            self.refresh_live()
        except Exception:
            pass
        self._start_polling()

    # =====================================================================
    # 顶部控制栏与传感器指示
    # =====================================================================

    def _build_header_panel(self):
        box = ttk.Frame(self, padding=(4, 2, 4, 6))
        box.pack(fill="x")

        row0 = ttk.Frame(box)
        row0.pack(fill="x")
        more_btn, self._more_menu = self._make_more_menu_btn(
            row0,
            tooltip=t("presence.rem.more_tip"),
            items=[
                (t("presence.rem.export"), self._export_reminder_rules),
                (t("presence.rem.import"), self._import_reminder_rules),
            ],
        )
        more_btn.pack(side="right")

        self.reminder_var = tk.BooleanVar(value=self.engine.is_reminder_enabled())
        ttk.Checkbutton(
            row0, text=t("presence.rem.enable"), variable=self.reminder_var,
            command=self._on_reminder_toggle,
        ).pack(side="left")

        self.summary_lbl = ttk.Label(row0, text="", style="Dim.TLabel")
        self.summary_lbl.pack(side="left", padx=(12, 0))

        # 提醒只依赖 VRChat / OSC / 说话检测，不展示无关的 Cookie 与状态切换暂停提示
        self.sensor_strip = SensorStatusStrip(box, keys=("vrc", "osc", "voice"))
        self.sensor_strip.pack(fill="x", pady=(6, 0))
        self.live_warn_lbl = self.sensor_strip.warn_lbl

        ttk.Separator(self).pack(fill="x", pady=(0, 6))

    def live_detail_text(self):
        return self.sensor_strip.detail_text

    def _on_reminder_toggle(self):
        if self._loading_globals:
            return
        self.config.set(bool(self.reminder_var.get()), "presence", "reminder_enabled")
        self.engine.reload_settings()
        self._update_summary()

    def _update_summary(self):
        rules = self._reminder_rules()
        enabled_cnt = sum(1 for r in rules if r.get("enabled", True))
        if not self.reminder_var.get():
            self.summary_lbl.config(text=t("presence.rem.summary_off", total=len(rules)))
        else:
            self.summary_lbl.config(text=t("presence.rem.summary_on", enabled=enabled_cnt, total=len(rules)))

    # =====================================================================
    # 提醒规则列表与编辑表单
    # =====================================================================

    def _reminder_rules(self):
        return normalize_reminder_rules(self.config.get("presence", "reminder_rules", default=None))

    def _save_reminder_rules(self, rules, select_id=None):
        norm = normalize_reminder_rules(rules)
        self.config.set(norm, "presence", "reminder_rules")
        if getattr(self.engine, "_demo_reminder_rules", None) is not None:
            self.engine._demo_reminder_rules = None
        if select_id:
            self._selected_reminder_id = select_id
        self._reload_reminder_tree()
        self._update_summary()
        self.engine.reload_settings()

    def _build_reminder_body(self):
        body = ttk.Frame(self, padding=(4, 0, 4, 2))
        body.pack(fill="both", expand=True)

        bar = ttk.Frame(body)
        bar.pack(fill="x", pady=(0, 5))
        _btn(bar, t("presence.rem.add_rule"), self._add_reminder_rule).pack(side="left")
        _btn(bar, t("common.copy"), self._copy_reminder_rule).pack(side="left", padx=(4, 0))
        _btn(bar, t("common.delete"), self._del_reminder_rule).pack(side="left", padx=(4, 0))
        _btn(bar, t("common.move_up"), lambda: self._move_reminder_rule(-1)).pack(side="left", padx=(10, 0))
        _btn(bar, t("common.move_down"), lambda: self._move_reminder_rule(1)).pack(side="left", padx=(4, 0))
        trig_tip = ttk.Label(bar, text=t("presence.rem.edge_lbl"), style="Dim.TLabel", cursor="question_arrow")
        trig_tip.pack(side="right")
        theme.add_tooltip(trig_tip, t("presence.rem.edge_tip"))

        cols = ("enabled", "name", "cooldown", "sound", "summary")
        tree_wrap = ttk.Frame(body)
        tree_wrap.pack(fill="x")
        tree_wrap.columnconfigure(0, weight=1)
        self.reminder_tree = ttk.Treeview(tree_wrap, columns=cols, show="headings", height=5, selectmode="browse")
        theme.fit_tree_columns(self.reminder_tree, (
            ("enabled", t("presence.ui.col.enabled"), 46, "w", False),
            ("name", t("presence.ui.col.name"), 130, "w", False),
            ("cooldown", t("presence.rem.col.cooldown"), 66, "w", False),
            ("sound", t("presence.rem.col.sound"), 56, "w", False),
            ("summary", t("presence.ui.col.conds"), 310, "w", True),
        ))
        rem_scroll = theme.AutoScrollbar(tree_wrap, orient="vertical", command=self.reminder_tree.yview)
        self.reminder_tree.configure(yscrollcommand=rem_scroll.set)
        self.reminder_tree.grid(row=0, column=0, sticky="nsew")
        rem_scroll.grid(row=0, column=1, sticky="ns")
        self.reminder_tree.tag_configure("dim", foreground=FG_DIM)
        self.reminder_tree.bind("<<TreeviewSelect>>", self._on_select_reminder_rule)

        self.reminder_form_holder = ttk.Frame(body)
        self.reminder_form_holder.pack(fill="both", expand=True, pady=(6, 0))

        self._reload_reminder_tree()
        self._update_summary()
        if self.reminder_tree.get_children():
            first_iid = self.reminder_tree.get_children()[0]
            self.reminder_tree.selection_set(first_iid)
            self.reminder_tree.focus(first_iid)

    def _reminder_tree_values(self, rule):
        r_rules = self.config.rules
        cond_summary = t("common.and_sep").join(
            summarize_condition(c, r_rules) for c in (rule.get("conditions") or [])
        ) or t("presence.rem.no_cond")
        return (
            "✓" if rule.get("enabled", True) else "×",
            rule.get("name", ""),
            t("presence.rem.cooldown_fmt", val=float(rule.get("cooldown_minutes", 10))),
            t("common.on") if rule.get("play_sound", False) else t("common.off"),
            cond_summary,
        )

    def _reload_reminder_tree(self):
        rules = self._reminder_rules()
        sel = self._selected_reminder_id
        self.reminder_tree.delete(*self.reminder_tree.get_children())
        for r in rules:
            tags = () if r.get("enabled", True) else ("dim",)
            self.reminder_tree.insert("", "end", iid=r["id"], values=self._reminder_tree_values(r), tags=tags)
        if sel and sel in self.reminder_tree.get_children():
            self.reminder_tree.selection_set(sel)
        elif self.reminder_tree.get_children():
            self.reminder_tree.selection_set(self.reminder_tree.get_children()[0])

    def _on_select_reminder_rule(self, _=None):
        self.flush_pending()
        sel = self.reminder_tree.selection()
        if not sel:
            return
        self._selected_reminder_id = sel[0]
        rule = next((r for r in self._reminder_rules() if r["id"] == self._selected_reminder_id), None)
        if rule:
            self._build_reminder_form(rule)

    def _add_reminder_rule(self):
        rules = self._reminder_rules()
        new_r = {
            "id": new_presence_rule_id("rrule"),
            "name": t("presence.rem.new_rule"),
            "enabled": True,
            "conditions": [{"type": "speech_idle", "operator": ">=", "minutes": 10}],
            "text": t("presence.rem.new_text"),
            "append_radar_matches": False,
            "play_sound": False,
            "cooldown_minutes": 10,
        }
        rules.append(new_r)
        self._save_reminder_rules(rules, select_id=new_r["id"])

    def _copy_reminder_rule(self):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        dup = copy.deepcopy(cur)
        dup["id"] = new_presence_rule_id("rrule")
        dup["name"] = cur.get("name", "") + t("common.copy_suffix")
        rules.insert(rules.index(cur) + 1, dup)
        self._save_reminder_rules(rules, select_id=dup["id"])

    def _del_reminder_rule(self):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        rules = [r for r in rules if r["id"] != cur["id"]]
        self._selected_reminder_id = None
        self._save_reminder_rules(rules)

    def _move_reminder_rule(self, delta):
        rules = self._reminder_rules()
        cur = next((r for r in rules if r["id"] == self._selected_reminder_id), None)
        if not cur:
            return
        i = rules.index(cur)
        j = i + delta
        if 0 <= j < len(rules):
            rules[i], rules[j] = rules[j], rules[i]
            self._save_reminder_rules(rules, select_id=cur["id"])

    def _build_reminder_form(self, rule):
        for w in self.reminder_form_holder.winfo_children():
            w.destroy()
        form = ttk.Frame(self.reminder_form_holder)
        form.pack(fill="both", expand=True)
        form.columnconfigure(1, weight=1)
        form.columnconfigure(3, weight=1)

        rid = rule["id"]
        self._reminder_form_rule_id = rid

        ttk.Label(form, text=t("presence.ui.lbl.rule_name")).grid(row=0, column=0, sticky="e", padx=(0, 6), pady=3)
        name_var = tk.StringVar(value=rule.get("name", ""))
        ttk.Entry(form, textvariable=name_var, width=18).grid(row=0, column=1, sticky="we", pady=3)

        ttk.Label(form, text=t("presence.rem.lbl.cooldown")).grid(row=0, column=2, sticky="e", padx=(10, 6), pady=3)
        opt_box = ttk.Frame(form)
        opt_box.grid(row=0, column=3, sticky="we", pady=3)
        cool_var = tk.StringVar(value=str(rule.get("cooldown_minutes", 10)))
        ttk.Entry(opt_box, textvariable=cool_var, width=6).pack(side="left")

        sound_var = tk.BooleanVar(value=bool(rule.get("play_sound", False)))
        ttk.Checkbutton(opt_box, text=t("presence.rem.lbl.sound"), variable=sound_var, command=lambda: flush_now()).pack(side="left", padx=(10, 0))

        en_var = tk.BooleanVar(value=bool(rule.get("enabled", True)))
        ttk.Checkbutton(opt_box, text=t("common.enabled"), variable=en_var, command=lambda: flush_now()).pack(side="left", padx=(10, 0))

        ttk.Label(form, text=t("presence.rem.lbl.text")).grid(row=1, column=0, sticky="e", padx=(0, 6), pady=3)
        text_var = tk.StringVar(value=rule.get("text", ""))
        ttk.Entry(form, textvariable=text_var, width=32).grid(row=1, column=1, columnspan=2, sticky="we", pady=3)

        append_var = tk.BooleanVar(value=bool(rule.get("append_radar_matches", False)))
        ttk.Checkbutton(
            form, text=t("presence.rem.lbl.append_radar"), variable=append_var, command=lambda: flush_now(),
        ).grid(row=1, column=3, sticky="w", padx=(10, 0), pady=3)

        ph_lbl = ttk.Label(
            form,
            text=t("presence.ui.placeholders"),
            style="Dim.TLabel",
            justify="left",
        )
        ph_lbl.grid(row=2, column=1, columnspan=3, sticky="we", pady=(0, 4))
        theme.bind_wraplength(ph_lbl, form, pad=130)

        cond_editor = ConditionListEditor(
            form, self.config, matcher=self.matcher, get_api=self.get_api,
            on_change=lambda immediate=False: flush_now() if immediate else queue(),
        )
        cond_editor.grid(row=3, column=0, columnspan=4, sticky="nsew", pady=(2, 0))
        cond_editor.set_conditions(rule.get("conditions") or [])
        form.rowconfigure(3, weight=1)
        self._reminder_cond_editor = cond_editor
        rule_eval = self.engine.get_state().get("rule_eval") or {}
        if rid in rule_eval:
            cond_editor.update_live_eval(rule_eval[rid].get("conds"))

        def writeback():
            rules = self._reminder_rules()
            cur = next((r for r in rules if r["id"] == rid), None)
            if cur is None:
                return
            nm = name_var.get().strip()
            if nm:
                cur["name"] = nm
            cur["enabled"] = bool(en_var.get())
            try:
                cur["cooldown_minutes"] = max(0.0, float(cool_var.get().strip() or 10))
            except ValueError:
                pass
            cur["play_sound"] = bool(sound_var.get())
            cur["text"] = text_var.get()
            cur["append_radar_matches"] = bool(append_var.get())
            cur["conditions"] = cond_editor.get_conditions()
            self.config.set(normalize_reminder_rules(rules), "presence", "reminder_rules", defer=True)
            if getattr(self.engine, "_demo_reminder_rules", None) is not None:
                self.engine._demo_reminder_rules = None
            if self.reminder_tree.exists(rid):
                tags = () if cur.get("enabled", True) else ("dim",)
                self.reminder_tree.item(rid, values=self._reminder_tree_values(cur), tags=tags)
            self._update_summary()
            self.engine.reload_settings()

        def queue(*_):
            self._queue_wb("rem:" + rid, writeback)

        def flush_now(*_):
            self._queue_wb("rem:" + rid, writeback)
            self.flush_pending()

        name_var.trace_add("write", queue)
        cool_var.trace_add("write", queue)
        text_var.trace_add("write", queue)

    # =====================================================================
    # 导入导出 / 刷新 / 同步
    # =====================================================================

    def _export_reminder_rules(self):
        self.flush_pending()
        path = filedialog.asksaveasfilename(
            parent=self, title=t("presence.rem.export_title"), defaultextension=".json",
            initialfile="reminder-rules-" + time.strftime("%Y%m%d") + ".json",
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        payload = reminder_rules_payload(self._reminder_rules())
        try:
            with open(path, "w", encoding="utf-8") as f:
                json.dump(payload, f, ensure_ascii=False, indent=2)
            self.sensor_strip.show_feedback(t("presence.rem.exported", count=len(payload["reminder_rules"])), OK)
        except OSError as exc:
            self.sensor_strip.show_feedback(t("settings.radar.export_failed", err=exc), ERR)

    def _import_reminder_rules(self):
        self.flush_pending()
        path = filedialog.askopenfilename(
            parent=self, title=t("presence.rem.import_title"),
            filetypes=[(t("common.json_files"), "*.json"), (t("common.all_files"), "*.*")],
        )
        if not path:
            return
        try:
            with open(path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError) as exc:
            self.sensor_strip.show_feedback(t("settings.radar.import_read_err", err=exc), ERR)
            return

        _new_s, new_r, skipped_invalid = load_presence_rules_payload(data)
        if not new_r:
            self.sensor_strip.show_feedback(t("presence.rem.import_empty"), WARN)
            return

        cur_r = self._reminder_rules()
        r_sigs = {reminder_rule_signature(r) for r in cur_r}
        r_ids = {r["id"] for r in cur_r}
        r_added, r_dup = 0, 0
        for r in new_r:
            sig = reminder_rule_signature(r)
            if sig in r_sigs:
                r_dup += 1
                continue
            if r["id"] in r_ids:
                r["id"] = new_presence_rule_id("rrule")
            cur_r.append(r)
            r_sigs.add(sig)
            r_ids.add(r["id"])
            r_added += 1

        if r_added:
            self._save_reminder_rules(cur_r)
        self.sensor_strip.show_feedback(
            t("presence.rem.imported", added=r_added, dup=r_dup, invalid=skipped_invalid),
            OK if r_added else WARN,
        )

    def refresh_radar_rules(self):
        if self._reminder_cond_editor is not None:
            self._reminder_cond_editor.refresh_radar_choices()

    def reload_from_config(self):
        """切换配置文件后彻底刷新提醒规则列表与编辑表单。"""
        self._clear_pending_wb()
        if getattr(self.engine, "_demo_reminder_rules", None) is not None:
            self.engine._demo_reminder_rules = None
        self._selected_reminder_id = None

        self._reload_reminder_tree()
        r_children = self.reminder_tree.get_children()
        if r_children:
            self.reminder_tree.selection_set(r_children[0])
            self._on_select_reminder_rule()
        else:
            self._reminder_cond_editor = None
            for w in self.reminder_form_holder.winfo_children():
                w.destroy()

        self.refresh_radar_rules()
        self._update_summary()
        self.engine.reload_settings()
        self.refresh_live()

    def refresh_live(self):
        st = self.engine.get_state()

        self._loading_globals = True
        try:
            if bool(self.reminder_var.get()) != bool(st["reminder_enabled"]):
                self.reminder_var.set(bool(st["reminder_enabled"]))
        finally:
            self._loading_globals = False

        self._update_summary()
        self.sensor_strip.refresh(st, include_pause=False, include_cookie=False)

        rule_eval = st.get("rule_eval") or {}
        if self._reminder_cond_editor is not None and self._reminder_form_rule_id in rule_eval:
            self._reminder_cond_editor.update_live_eval(rule_eval[self._reminder_form_rule_id].get("conds"))
