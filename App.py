# utf-8
"""
腾讯文档收集表 - 图形界面填写工具

功能：
- 可视化管理表单地址
- 一键扫描题目，自动生成预填输入框
- 时间下拉菜单定时提交
- 运行日志实时显示
"""
import json
import queue
import sys
import threading
import time
import datetime
from pathlib import Path

import tkinter as tk
from tkinter import ttk, messagebox

BASE = Path(__file__).parent
sys.path.insert(0, str(BASE))

from playwright.sync_api import sync_playwright  # noqa: E402
import AutoFillPW as base  # noqa: E402
import PrefillPW as pre  # noqa: E402

KIND_LABEL = {
    "text": "文本",
    "number": "数字",
    "date": "日期",
    "radio": "单选",
    "checkbox": "多选",
    "select": "下拉",
}

LOG_QUEUE = queue.Queue()
confirm_event = threading.Event()


def post(kind, **payload):
    LOG_QUEUE.put((kind, payload))


def gui_log(msg):
    post("log", msg=msg)
    try:
        base.log(msg)
    except Exception:
        pass


def request_confirm(title, msg):
    """在工作线程里请求主线程弹窗确认，返回 True 表示用户已点确定"""
    confirm_event.clear()
    post("confirm", title=title, msg=msg)
    confirm_event.wait(timeout=600)
    return confirm_event.is_set()


def make_time_values():
    values = []
    for hour in range(24):
        for minute in range(0, 60, 5):
            values.append(f"{hour:02d}:{minute:02d}:00")
    return values


def sleep_until(page, target):
    """分段等待到目标时间，期间若浏览器被关闭则立即报错"""
    last_log = 0
    while True:
        remaining = (target - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            return
        if page.is_closed():
            raise RuntimeError("浏览器页面已关闭，无法继续定时提交")
        if time.time() - last_log >= 30:
            gui_log(f"距提交还剩 {remaining:.0f} 秒")
            last_log = time.time()
        time.sleep(min(0.5, remaining))


def wait_login(page, timeout=None):
    waited = 0
    while True:
        try:
            if page.is_closed():
                return False
        except Exception:
            return False
        try:
            btn = page.locator("#header-login-btn")
            still_login = btn.count() and btn.first.is_visible()
            qr_visible = False
            for text in ("扫码", "快捷登录", "微信扫码"):
                try:
                    if page.locator(f"text={text}").first.is_visible():
                        qr_visible = True
                        break
                except Exception:
                    pass
            if not still_login and not qr_visible:
                return True
        except Exception:
            return True
        if waited % 10 == 0:
            gui_log("请在弹出的浏览器中扫码/快捷登录，登录完成后会自动继续...")
        time.sleep(1)
        waited += 1
        if timeout is not None and waited >= timeout:
            return False


def open_context(p, profile_dir):
    return p.chromium.launch_persistent_context(
        user_data_dir=str(profile_dir),
        channel="msedge",
        headless=False,
        viewport={"width": 1280, "height": 900},
    )


def worker_scan(cfg, scan_url, profile_dir, cookie_file):
    with sync_playwright() as p:
        context = open_context(p, profile_dir)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            base.apply_cookies(context, cookie_file)
            gui_log(f"打开扫描页面: {scan_url}")
            page.goto(scan_url, wait_until="domcontentloaded")
            page.wait_for_timeout(2000)

            # 检测是否未登录：WPS 表单要求登录才能填写
            try:
                need_login = page.evaluate("() => document.body.innerText.includes('需要登录才能填写')")
            except Exception:
                need_login = False
            if need_login:
                request_confirm(
                    "请登录 WPS",
                    "当前表单需要登录 WPS（金山）账号才能填写。\n请在浏览器中点页面上的「登 录」扫码登录，\n登录完成后回到这里点「确定」继续扫描。",
                )

            pre.wait_for_any_field(page, cfg)
            fields = []
            for _ in range(5):
                fields = pre.scan_fields(page)
                if fields:
                    break
                page.wait_for_timeout(2000)
            gui_log(f"扫描完成，识别到 {len(fields)} 个字段")
            post("scan_done", fields=fields)
        except Exception as exc:
            gui_log(f"扫描失败: {exc}")
            post("scan_done", fields=[])
        finally:
            context.close()


def worker_submit(cfg, url, profile_dir, cookie_file, target, data):
    with sync_playwright() as p:
        context = open_context(p, profile_dir)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            base.apply_cookies(context, cookie_file)
            gui_log(f"打开填写页面: {url}")
            page.goto(url, wait_until="domcontentloaded")
            if not wait_login(page):
                gui_log("登录未完成，已取消提交")
                post("submit_done", status=None, detail="登录未完成")
                return

            if target:
                wait = (target - datetime.datetime.now()).total_seconds()
                if wait > 0:
                    gui_log(f"已设置定时：{target:%Y-%m-%d %H:%M:%S}，开始校准刷新")
                    base.timed_reload(page, target)
                    gui_log("校准完成，已在到点完成刷新")
                else:
                    gui_log("目标时间已过，立即刷新")
                    page.reload(wait_until="domcontentloaded")
            else:
                # 立即提交：字段已出现就不刷新
                if not pre.wait_for_any_field(page, cfg, timeout_seconds=1.0):
                    page.reload(wait_until="domcontentloaded")

            pre.wait_for_any_field(page, cfg)
            pre.apply_answers(page, data)
            base.click_submit(page, cfg)
            status, detail = base.check_result(page, cfg)
            if status is True:
                gui_log(f"提交成功：{detail}")
                base.notify(cfg, "提交成功", detail, success=True)
                post("submit_done", status=True, detail=detail)
            else:
                gui_log(f"提交结果未确认：{detail}")
                base.save_evidence(page, cfg, "app_error")
                base.notify(cfg, "提交失败", detail, success=False)
                post("submit_done", status=False, detail=detail)
        except Exception as exc:
            base.log(f"执行失败: {exc}", "ERROR")
            base.save_evidence(page, cfg, "app_error")
            base.notify(cfg, "提交失败", str(exc), success=False)
            gui_log(f"执行失败: {exc}")
            post("submit_done", status=None, detail=str(exc))
        finally:
            context.close()


def worker_login(profile_dir, cookie_file, login_url):
    with sync_playwright() as p:
        context = open_context(p, profile_dir)
        page = None
        try:
            page = context.pages[0] if context.pages else context.new_page()
            gui_log("已打开表单页面，请在浏览器中完成登录（点页面上的「登 录」扫码），登录成功后会自动保存并关闭")
            page.goto(login_url, wait_until="domcontentloaded")

            # 自动检测登录：题目输入框从禁用变为可填写即认为登录成功，最多等 5 分钟
            deadline = time.time() + 300
            logged_in = False
            while time.time() < deadline:
                try:
                    if page.is_closed():
                        break
                except Exception:
                    break
                try:
                    logged_in = page.evaluate(
                        "() => {"
                        "  const body = document.body.innerText || '';"
                        "  if (body.includes('需要登录才能填写')) return false;"
                        "  const els = document.querySelectorAll('textarea[placeholder], input[placeholder]');"
                        "  return els.length > 0 && Array.from(els).some(t => !t.disabled);"
                        "}"
                    )
                except Exception:
                    logged_in = False
                if logged_in:
                    break
                time.sleep(1)

            if logged_in:
                cookies = context.cookies()
                saved = [{"name": c["name"], "value": c["value"],
                          "domain": c.get("domain", ""), "path": c.get("path", "/")}
                         for c in cookies
                         if (c.get("domain") or "").endswith(("wps.cn", "kdocs.cn", "qq.com", "wps.com"))]
                cookie_file.write_text(json.dumps(saved, ensure_ascii=False, indent=2), encoding="utf-8")
                gui_log(f"登录成功，已保存 {len(saved)} 条 Cookie")
                post("login_done", ok=True, count=len(saved))
            else:
                gui_log("未检测到登录完成，登录未保存")
                post("login_done", ok=False, count=0)
        except Exception as exc:
            gui_log(f"登录失败: {exc}")
            post("login_done", ok=False, count=0)
        finally:
            context.close()


class App:
    def __init__(self, root):
        self.root = root
        root.title("腾讯文档收集表填写工具")
        root.geometry("720x680")
        root.minsize(620, 560)

        self.cfg = base.load_config()
        self.fields = []
        self.answer_vars = []
        self.answer_widgets = []
        self.busy = False

        self._build_ui()
        self._load_existing()

        self.root.after(100, self._poll)

    # ---------- UI ----------
    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        top = ttk.LabelFrame(self.root, text="表单设置")
        top.pack(fill="x", padx=10, pady=6)

        ttk.Label(top, text="表单地址").grid(row=0, column=0, sticky="w", **pad)
        self.url_var = tk.StringVar(value=self.cfg.get("form_url", ""))
        self.url_entry = ttk.Entry(top, textvariable=self.url_var, width=60)
        self.url_entry.grid(row=0, column=1, sticky="we", **pad)

        ttk.Label(top, text="扫描地址").grid(row=1, column=0, sticky="w", **pad)
        self.scan_var = tk.StringVar(value=self.cfg.get("scan_url", ""))
        self.scan_entry = ttk.Entry(top, textvariable=self.scan_var, width=60)
        self.scan_entry.grid(row=1, column=1, sticky="we", **pad)

        btn_row = ttk.Frame(top)
        btn_row.grid(row=2, column=0, columnspan=2, sticky="w", **pad)
        self.login_btn = ttk.Button(btn_row, text="登录（扫码）", command=self.on_login)
        self.login_btn.pack(side="left")
        self.scan_btn = ttk.Button(btn_row, text="扫描题目", command=self.on_scan)
        self.scan_btn.pack(side="left", padx=6)
        ttk.Button(btn_row, text="保存地址", command=self.on_save).pack(side="left")
        ttk.Label(top, text="提示：扫描地址默认和表单地址一致；有预览页可单独填预览地址").grid(
            row=3, column=0, columnspan=2, sticky="w", **pad)

        top.columnconfigure(1, weight=1)

        # 预填区域
        fill_frame = ttk.LabelFrame(self.root, text="预填内容")
        fill_frame.pack(fill="both", expand=True, padx=10, pady=6)

        self.canvas = tk.Canvas(fill_frame, highlightthickness=0)
        self.scrollbar = ttk.Scrollbar(fill_frame, orient="vertical", command=self.canvas.yview)
        self.inner = ttk.Frame(self.canvas)
        self.inner.bind("<Configure>", lambda e: self.canvas.configure(scrollregion=self.canvas.bbox("all")))
        self.canvas.create_window((0, 0), window=self.inner, anchor="nw")
        self.canvas.configure(yscrollcommand=self.scrollbar.set)

        self.canvas.pack(side="left", fill="both", expand=True)
        self.scrollbar.pack(side="right", fill="y")

        # 提交设置
        submit_frame = ttk.LabelFrame(self.root, text="提交设置")
        submit_frame.pack(fill="x", padx=10, pady=6)

        self.schedule_var = tk.BooleanVar(value=False)
        ttk.Checkbutton(submit_frame, text="定时提交", variable=self.schedule_var,
                        command=self._toggle_schedule).grid(row=0, column=0, sticky="w", **pad)

        ttk.Label(submit_frame, text="日期").grid(row=0, column=1, sticky="e", **pad)
        self.date_var = tk.StringVar(value=datetime.date.today().strftime("%Y-%m-%d"))
        self.date_entry = ttk.Entry(submit_frame, textvariable=self.date_var, width=12)
        self.date_entry.grid(row=0, column=2, sticky="w", **pad)

        ttk.Label(submit_frame, text="时间").grid(row=0, column=3, sticky="e", **pad)
        now = datetime.datetime.now()
        self.hour_var = tk.StringVar(value=f"{now.hour:02d}")
        self.minute_var = tk.StringVar(value=f"{now.minute:02d}")
        self.second_var = tk.StringVar(value=f"{now.second:02d}")
        time_row = ttk.Frame(submit_frame)
        time_row.grid(row=0, column=4, sticky="w")
        self.hour_spin = tk.Spinbox(time_row, from_=0, to=23, textvariable=self.hour_var,
                                    width=3, format="%02.0f", wrap=True)
        self.hour_spin.pack(side="left")
        ttk.Label(time_row, text=":").pack(side="left")
        self.minute_spin = tk.Spinbox(time_row, from_=0, to=59, textvariable=self.minute_var,
                                      width=3, format="%02.0f", wrap=True)
        self.minute_spin.pack(side="left")
        ttk.Label(time_row, text=":").pack(side="left")
        self.second_spin = tk.Spinbox(time_row, from_=0, to=59, textvariable=self.second_var,
                                      width=3, format="%02.0f", wrap=True)
        self.second_spin.pack(side="left")

        self.submit_btn = ttk.Button(submit_frame, text="开始提交", command=self.on_submit)
        self.submit_btn.grid(row=0, column=5, sticky="e", padx=12)

        # 日志
        log_frame = ttk.LabelFrame(self.root, text="运行日志")
        log_frame.pack(fill="both", padx=10, pady=6)
        self.log_text = tk.Text(log_frame, height=8, state="disabled", wrap="word")
        self.log_text.pack(fill="both", expand=True, padx=4, pady=4)

        self._toggle_schedule()

    def _toggle_schedule(self):
        state = "normal" if self.schedule_var.get() else "disabled"
        self.date_entry.configure(state=state)
        self.hour_spin.configure(state=state)
        self.minute_spin.configure(state=state)
        self.second_spin.configure(state=state)

    def _load_existing(self):
        prefill_path = base.resolve_path(self.cfg.get("prefill_file", "prefill.json"))
        if prefill_path.exists():
            try:
                data = json.loads(prefill_path.read_text(encoding="utf-8"))
                self._render_fields(data.get("fields", []))
                gui_log(f"已载入 {prefill_path.name}")
            except Exception:
                pass

    def _render_fields(self, fields):
        for widget in self.inner.winfo_children():
            widget.destroy()
        self.fields = fields
        self.answer_vars = []
        self.answer_widgets = []

        if not fields:
            ttk.Label(self.inner, text="尚未扫描题目，点击上方「扫描题目」按钮").pack(anchor="w", padx=6, pady=6)
            return

        for field in fields:
            row = ttk.Frame(self.inner)
            row.pack(fill="x", padx=6, pady=3)

            kind = field.get("kind", "text")
            label = field.get("label") or field.get("placeholder") or f"第{field.get('index', 0) + 1}题"
            title = f"{KIND_LABEL.get(kind, '文本')} · {label}"
            ttk.Label(row, text=title, width=40, anchor="w").pack(side="left")

            var = tk.StringVar(value=field.get("answer", ""))
            options = field.get("options") or []

            if kind in ("radio", "select") and options:
                widget = ttk.Combobox(row, textvariable=var, values=options, width=34)
            else:
                widget = ttk.Entry(row, textvariable=var, width=36)

            widget.pack(side="left", fill="x", expand=True, padx=(8, 0))
            self.answer_vars.append(var)
            self.answer_widgets.append(widget)

    # ---------- actions ----------
    def _current_cfg(self):
        form_url = self.url_var.get().strip()
        scan_url = self.scan_var.get().strip() or form_url
        self.cfg["form_url"] = form_url
        self.cfg["scan_url"] = scan_url
        return self.cfg

    def on_save(self):
        cfg = self._current_cfg()
        CONFIG_FILE = base.CONFIG_FILE
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        gui_log("配置已保存")

    def on_login(self):
        if self.busy:
            return
        self._start_busy()
        login_url = self.cfg.get("form_url") or self.cfg.get("scan_url") or "https://f.wps.cn/"
        threading.Thread(target=worker_login, daemon=True, args=(
            base.resolve_path(self.cfg.get("profile_dir", ".edge_profile_pw")),
            base.resolve_path(self.cfg.get("cookie_file", "qqdoc_cookies.json")),
            login_url,
        )).start()
        gui_log("已发起登录，请在浏览器中完成扫码登录，登录成功后会自动保存")

    def on_scan(self):
        if self.busy:
            return
        cfg = self._current_cfg()
        form_url = cfg["form_url"]
        if not form_url:
            messagebox.showwarning("提示", "请先填写表单地址")
            return
        self._start_busy()
        threading.Thread(target=worker_scan, daemon=True, args=(
            cfg,
            cfg["scan_url"] or form_url,
            base.resolve_path(cfg["profile_dir"]),
            base.resolve_path(cfg["cookie_file"]),
        )).start()

    def on_submit(self):
        if self.busy:
            return
        if not self.fields:
            messagebox.showwarning("提示", "请先扫描题目")
            return

        answers = [v.get().strip() for v in self.answer_vars]
        if not any(answers):
            messagebox.showwarning("提示", "请至少填写一个答案")
            return

        cfg = self._current_cfg()
        data = {"fields": []}
        for field, answer in zip(self.fields, answers):
            data["fields"].append({
                "kind": field.get("kind", "text"),
                "index_in_kind": field.get("index_in_kind", 0),
                "label": field.get("label", ""),
                "answer": answer,
            })

        # 保存到 prefill.json 以便下次继续用
        prefill_path = base.resolve_path(cfg.get("prefill_file", "prefill.json"))
        prefill_path.write_text(json.dumps({
            "form_url": cfg["form_url"],
            "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "说明": "由 App.py 自动生成",
            "fields": [dict(f, answer=a) for f, a in zip(self.fields, answers)],
        }, ensure_ascii=False, indent=2), encoding="utf-8")

        target = None
        if self.schedule_var.get():
            date_text = self.date_var.get().strip()
            hh = self.hour_var.get().strip()
            mm = self.minute_var.get().strip()
            ss = self.second_var.get().strip()
            time_text = f"{hh}:{mm}:{ss}"
            try:
                target = datetime.datetime.strptime(f"{date_text} {time_text}", "%Y-%m-%d %H:%M:%S")
            except Exception:
                messagebox.showwarning("提示", "日期或时间格式不正确")
                return

        self._start_busy()
        threading.Thread(target=worker_submit, daemon=True, args=(
            cfg,
            cfg["form_url"],
            base.resolve_path(cfg["profile_dir"]),
            base.resolve_path(cfg["cookie_file"]),
            target,
            data,
        )).start()

    def _start_busy(self):
        self.busy = True
        self.login_btn.configure(state="disabled")
        self.scan_btn.configure(state="disabled")
        self.submit_btn.configure(state="disabled")

    def _stop_busy(self):
        self.busy = False
        self.login_btn.configure(state="normal")
        self.scan_btn.configure(state="normal")
        self.submit_btn.configure(state="normal")

    # ---------- 消息处理 ----------
    def _poll(self):
        try:
            while True:
                kind, payload = LOG_QUEUE.get_nowait()
                self._handle(kind, payload)
        except queue.Empty:
            pass
        self.root.after(100, self._poll)

    def _handle(self, kind, payload):
        if kind == "log":
            self._append_log(payload["msg"])
        elif kind == "confirm":
            messagebox.showinfo(payload["title"], payload["msg"])
            confirm_event.set()
        elif kind == "scan_done":
            fields = payload["fields"]
            self._render_fields(fields)
            self._stop_busy()
            if fields:
                gui_log(f"已生成 {len(fields)} 个预填输入框，请填写后点「开始提交」")
            else:
                gui_log("未识别到字段：请确认表单已开放，或检查扫描地址")
        elif kind == "login_done":
            self._stop_busy()
            ok = payload["ok"]
            if ok:
                messagebox.showinfo("完成", f"登录成功，已保存 {payload['count']} 条 Cookie")
            else:
                messagebox.showwarning("未完成", "登录未完成，请重试")

        elif kind == "submit_done":
            self._stop_busy()
            status = payload["status"]
            detail = payload["detail"]
            if status is True:
                messagebox.showinfo("完成", f"提交成功：{detail}")
            elif status is False:
                messagebox.showwarning("未确认", f"提交结果未确认：{detail}")
            else:
                messagebox.showerror("失败", f"执行失败：{detail}")

    def _append_log(self, msg):
        stamp = datetime.datetime.now().strftime("%H:%M:%S")
        self.log_text.configure(state="normal")
        self.log_text.insert("end", f"[{stamp}] {msg}\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")


def main():
    try:
        root = tk.Tk()
        App(root)
        root.mainloop()
    except Exception:
        import traceback
        err = traceback.format_exc()
        try:
            log_dir = BASE / "logs"
            log_dir.mkdir(parents=True, exist_ok=True)
            (log_dir / "startup_error.log").write_text(err, encoding="utf-8")
        except Exception:
            pass
        try:
            messagebox.showerror("启动失败", err)
        except Exception:
            print(err)
        raise


if __name__ == "__main__":
    main()
