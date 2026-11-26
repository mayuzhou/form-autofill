# utf-8
"""
腾讯文档收集表 - Playwright 浏览器自动填写脚本（工程化版）

特点：
- 配置和代码分离：参数放在同目录 config.json
- 用 Playwright 驱动本机 Edge，不需要额外下载浏览器
- 复用 qqdoc_cookies.json 的登录态和持久化浏览器配置
- 从 request.txt 的 Referer 自动识别表单地址
- 从 data.txt 读取数据，自动识别文本输入框并填入
- 提交前逐题校验填写内容，提交后回读页面文本判断结果
- 失败自动截图、保存页面文本、记录日志，并支持声音/企业微信机器人通知

用法:
    python AutoFillPW.py
"""
import json
import time
import datetime
import re
from pathlib import Path

from playwright.sync_api import sync_playwright

BASE = Path(__file__).parent
CONFIG_FILE = BASE / "config.json"
REQUEST_FILE = BASE / "request.txt"
FALLBACK_URL = "https://f.wps.cn/ksform/w/write/m99Purq9#routePromt"

DEFAULT_CONFIG = {
    "form_url": "",
    "data_file": "data.txt",
    "cookie_file": "qqdoc_cookies.json",
    "profile_dir": ".edge_profile_pw",
    "input_selector": (
        'textarea[placeholder*="请输入"], textarea[placeholder*="填写"], '
        'input[type="text"][placeholder*="请输入"], input[type="text"][placeholder*="填写"]'
    ),
    "input_timeout": 60,
    "submit_button_text": "提交",
    "confirm_button_text": "确认",
    "submit_timeout": 10,
    "confirm_timeout": 3,
    "result_wait_ms": 1500,
    "success_keywords": ["提交成功", "已提交", "成功"],
    "failure_keywords": ["服务繁忙", "失败", "错误", "已结束", "已截止", "重复提交", "请登录"],
    "screenshot_on_failure": True,
    "sound_alert": True,
    "webhook_url": "",
    "log_dir": "logs",
}

log_file = BASE / "logs" / "run.log"
log_dir = BASE / "logs"


def log(msg, level="INFO"):
    line = f"[{datetime.datetime.now():%H:%M:%S.%f}] [{level}] {msg}"
    print(line)
    try:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        with log_file.open("a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def resolve_path(value):
    path = Path(value)
    return path if path.is_absolute() else BASE / path


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_FILE.exists():
        try:
            cfg.update(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
        except Exception as exc:
            print(f"读取 config.json 失败，使用默认配置: {exc}")
    else:
        CONFIG_FILE.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"已生成默认配置: {CONFIG_FILE}")
    return cfg


def get_form_url(cfg) -> str:
    if cfg.get("form_url"):
        return str(cfg["form_url"])
    if REQUEST_FILE.exists():
        for line in REQUEST_FILE.read_text(encoding="utf-8").splitlines():
            if line.lower().startswith("referer:"):
                return line.split(":", 1)[1].strip()
    return FALLBACK_URL


def load_data(path):
    if not path.exists():
        raise FileNotFoundError(f"找不到 {path}")
    return [line.rstrip("\n") for line in path.read_text(encoding="utf-8").splitlines()
            if line.strip()]


def apply_cookies(context, cookie_file):
    if not cookie_file.exists():
        log("未找到 Cookie 文件，将尝试手动登录", "WARN")
        return
    data = json.loads(cookie_file.read_text(encoding="utf-8"))
    items = []
    if isinstance(data, list):
        # 新格式：[{"name": ..., "value": ..., "domain": ..., "path": ...}]
        for c in data:
            if not isinstance(c, dict):
                continue
            name, value = c.get("name"), c.get("value")
            if not name or value is None:
                continue
            item = {"name": name, "value": value, "path": c.get("path", "/")}
            if c.get("domain"):
                item["domain"] = c["domain"]
            items.append(item)
    else:
        # 旧格式：{name: value}，默认腾讯文档 .qq.com
        items = [{"name": name, "value": value, "domain": ".qq.com", "path": "/"}
                 for name, value in data.items()]
    try:
        context.add_cookies(items)
        log(f"已注入 {len(items)} 条 Cookie")
    except Exception as exc:
        log(f"注入 Cookie 失败（可手动登录）: {exc}", "WARN")


def ensure_login(page):
    login_btn = page.locator("#header-login-btn")
    try:
        need_login = "login" in page.url or "passport" in page.url
        if not need_login and login_btn.count() and login_btn.first.is_visible():
            need_login = True
        if need_login:
            print("未登录：请在打开的 Edge 窗口中扫码/快捷登录，完成后按回车继续...")
            input()
            log("登录完成，继续执行")
    except Exception as exc:
        log(f"登录状态检测异常: {exc}", "WARN")


def wait_inputs(page, cfg, count):
    timeout = int(cfg["input_timeout"])
    selector = cfg["input_selector"]
    end = time.time() + timeout
    visible = []
    while time.time() < end:
        locator = page.locator(selector)
        visible = [locator.nth(i) for i in range(locator.count())
                   if locator.nth(i).is_visible()]
        if len(visible) >= count:
            return visible
        page.wait_for_timeout(200)
    return visible


def fill_answers(page, cfg, data_lines):
    elements = wait_inputs(page, cfg, len(data_lines))
    log(f"识别到 {len(elements)} 个可填输入框，数据 {len(data_lines)} 条")
    if not elements:
        raise RuntimeError("没有识别到输入框，请检查页面或调整 config.json 的 input_selector")
    if len(elements) < len(data_lines):
        raise RuntimeError(
            f"输入框数量不足：识别到 {len(elements)} 个，数据有 {len(data_lines)} 条，已停止避免错填"
        )
    for el, text in zip(elements, data_lines):
        el.fill(text)
    log("填写完成，开始提交前校验")

    for index, (el, expected) in enumerate(zip(elements, data_lines), 1):
        actual = el.input_value()
        if actual.strip() != expected.strip():
            raise RuntimeError(f"第 {index} 题校验失败：期望 {expected!r}，实际 {actual!r}")
    log("提交前校验通过")


DISMISS_SELECTORS = [
    'button:has-text("我知道了")',
    'button:has-text("知道了")',
    'button:has-text("好的")',
    'button:has-text("确定")',
    'button:has-text("关闭")',
    'button:has-text("跳过")',
    '[aria-label="关闭"]',
    '[aria-label="Close"]',
]


def dismiss_blocking_popups(page):
    """关闭可能遮挡提交按钮的提示弹窗"""
    for selector in DISMISS_SELECTORS:
        try:
            locator = page.locator(selector).first
            if locator.count() and locator.is_visible():
                locator.click()
                log(f"已关闭遮挡弹窗: {selector}", "INFO")
                page.wait_for_timeout(300)
        except Exception:
            pass


def safe_click(page, locator):
    """先尝试普通点击，被遮挡时改用 JS 直接触发点击事件"""
    try:
        locator.scroll_into_view_if_needed()
        locator.click()
    except Exception as exc:
        log(f"普通点击失败，改用 JS 点击: {exc}", "WARN")
        locator.evaluate("el => el.click()")


BLUE_BUTTON_JS = """() => {
  const candidates = Array.from(document.querySelectorAll(
    'button, [role="button"], [class*="primary"], [class*="submit"], [class*="commit"], [class*="confirm"]'
  ));
  const visible = el => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const isBlue = el => {
    const c = getComputedStyle(el).backgroundColor || '';
    const m = c.match(/rgba?\\((\\d+),\\s*(\\d+),\\s*(\\d+)/);
    if (!m) return false;
    const r = +m[1], g = +m[2], b = +m[3];
    return b > 120 && b > r + 20 && b > g + 10;
  };
  const blue = candidates.filter(visible).filter(isBlue);
  const target = blue.length ? blue[blue.length - 1] : null;
  if (!target) return false;
  target.click();
  return true;
}"""


def click_blue_button(page):
    """按蓝色按钮识别并点击提交（适用于按钮没有明确文字的场合）"""
    try:
        if page.evaluate(BLUE_BUTTON_JS):
            log("已通过蓝色按钮识别并点击提交", "INFO")
            return True
    except Exception as exc:
        log(f"蓝色按钮识别失败: {exc}", "WARN")
    return False


HISTORY_CLEAR_JS = """() => {
  const all = Array.from(document.querySelectorAll('button, a, [role="button"], div, span'));
  const norm = el => (el.innerText || '').replace(/\\s+/g, ' ');
  const score = t => /清空|清除/.test(t) ? 2 : (/历史记录/.test(t) ? 1 : 0);
  const targets = all.filter(el => {
    const t = norm(el);
    if (!score(t)) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    return t.length < 40;
  });
  if (!targets.length) return false;
  targets.sort((a, b) => {
    const sa = score(norm(a)), sb = score(norm(b));
    if (sb !== sa) return sb - sa;
    return norm(a).length - norm(b).length;
  });
  targets[0].click();
  return true;
}"""


def click_history_clear(page):
    """点击含「历史记录」文字的遮挡框（清空/清除历史记录等）"""
    try:
        if page.evaluate(HISTORY_CLEAR_JS):
            log("已点击「历史记录」遮挡框", "INFO")
            return True
    except Exception as exc:
        log(f"处理「历史记录」弹窗失败: {exc}", "WARN")
    return False


CLICK_TEXT_JS = """(text) => {
  const norm = s => (s || '').replace(/\\s+/g, '');
  const want = norm(text);
  const cands = Array.from(document.querySelectorAll(
    'button, [role="button"], input[type="submit"], input[type="button"], a'
  ));
  const target = cands.find(el => {
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const t = norm(el.innerText || el.value || el.getAttribute('aria-label') || '');
    return t === want || (want.length > 0 && t.includes(want));
  });
  if (!target) return false;
  target.click();
  return true;
}"""


def click_by_text(page, text):
    """按文字点击按钮，忽略空格（例如「提 交」也能命中「提交」）"""
    if not text:
        return False
    try:
        if page.evaluate(CLICK_TEXT_JS, text):
            log(f'已按文字点击「{text}」', "INFO")
            return True
    except Exception as exc:
        log(f'按文字点击失败: {exc}', "WARN")
    return False


def click_submit(page, cfg):
    dismiss_blocking_popups(page)
    submit_text = cfg["submit_button_text"]

    clicked = click_by_text(page, submit_text)
    if not clicked:
        if click_history_clear(page):
            page.wait_for_timeout(200)
            clicked = click_by_text(page, submit_text)
    if not clicked:
        clicked = click_blue_button(page)
    if not clicked:
        raise RuntimeError("未找到提交按钮")

    page.wait_for_timeout(300)
    for text in (cfg["confirm_button_text"], "确定"):
        if click_by_text(page, text):
            log(f"已点击确认（{text}）")
            break


def check_result(page, cfg):
    page.wait_for_timeout(int(cfg["result_wait_ms"]))
    body = re.sub(r"\s+", " ", page.locator("body").inner_text())
    log(f"页面反馈: {body[:300]}")

    for keyword in cfg["failure_keywords"]:
        if keyword in body:
            return False, f"命中失败关键词：{keyword}"
    for keyword in cfg["success_keywords"]:
        if keyword in body:
            return True, f"命中成功关键词：{keyword}"
    return None, "未识别到明确结果"


def wait_until(page, target):
    last_log = 0
    while True:
        remaining = (target - datetime.datetime.now()).total_seconds()
        if remaining <= 0:
            return
        if page.is_closed():
            raise RuntimeError("浏览器页面已关闭，无法继续定时提交")
        if time.time() - last_log >= 30:
            log(f"距刷新还有 {remaining:.0f} 秒")
            last_log = time.time()
        time.sleep(min(0.5, remaining))


def timed_reload(page, target, samples=3):
    """倒计时期间反复刷新统计平均耗时，提前触发最终刷新，使刷新刚好在到点完成"""
    durations = []
    for i in range(samples):
        remaining = (target - datetime.datetime.now()).total_seconds()
        if remaining <= 2:
            break
        if page.is_closed():
            raise RuntimeError("浏览器页面已关闭")
        t0 = time.time()
        try:
            page.reload(wait_until="domcontentloaded", timeout=15000)
            durations.append(time.time() - t0)
            log(f"校准刷新 {len(durations)}/{samples} 耗时 {durations[-1]:.3f}s")
        except Exception as exc:
            log(f"校准刷新失败: {exc}", "WARN")
        time.sleep(1.0)

    if durations:
        avg = sum(durations) / len(durations)
        lead = avg + 0.02
        log(f"平均刷新耗时 {avg:.3f}s，将提前 {lead:.3f}s 开始最终刷新")
    else:
        lead = 0.0
        log("未能校准刷新，退化为到点刷新", "WARN")

    start_at = target - datetime.timedelta(seconds=lead)
    wait_until(page, start_at)
    t0 = time.time()
    page.reload(wait_until="domcontentloaded")
    log(f"最终刷新完成，本次耗时 {time.time() - t0:.3f}s")


def save_evidence(page, cfg, tag):
    if not cfg.get("screenshot_on_failure") or page is None:
        return
    log_dir.mkdir(parents=True, exist_ok=True)
    stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M%S")
    try:
        shot = log_dir / f"{tag}_{stamp}.png"
        page.screenshot(path=str(shot), full_page=True)
        log(f"已保存截图: {shot}", "WARN")
    except Exception as exc:
        log(f"截图失败: {exc}", "WARN")
    try:
        text_file = log_dir / f"{tag}_{stamp}.txt"
        text_file.write_text(page.locator("body").inner_text(), encoding="utf-8")
        log(f"已保存页面文本: {text_file}", "WARN")
    except Exception as exc:
        log(f"页面文本保存失败: {exc}", "WARN")


def notify(cfg, title, message, success=False):
    if cfg.get("sound_alert"):
        try:
            import winsound
            if success:
                winsound.Beep(1000, 250)
            else:
                winsound.Beep(400, 500)
                winsound.Beep(300, 500)
        except Exception:
            pass

    url = cfg.get("webhook_url")
    if url:
        try:
            import requests
            payload = {"msgtype": "text", "text": {"content": f"{title}\n{message}"}}
            requests.post(url, json=payload, timeout=5)
            log("已发送 Webhook 通知")
        except Exception as exc:
            log(f"Webhook 通知失败: {exc}", "WARN")


def main():
    global log_file, log_dir

    cfg = load_config()
    log_dir = resolve_path(cfg["log_dir"])
    log_dir.mkdir(parents=True, exist_ok=True)
    log_file = log_dir / f"run_{datetime.datetime.now():%Y%m%d}.log"

    url = get_form_url(cfg)
    data_file = resolve_path(cfg["data_file"])
    cookie_file = resolve_path(cfg["cookie_file"])
    profile_dir = resolve_path(cfg["profile_dir"])
    data_lines = load_data(data_file)

    log(f"表单地址: {url}")
    log(f"待填数据: {len(data_lines)} 条")
    log(f"日志文件: {log_file}")

    ch = input("是否定时提交？(y/n，直接回车为立即提交): ").strip().lower()
    target = None
    if ch == "y":
        s = input("输入执行时间 (格式 YYYY-MM-DD HH:MM:SS): ")
        target = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M:%S")

    page = None
    with sync_playwright() as p:
        context = p.chromium.launch_persistent_context(
            user_data_dir=str(profile_dir),
            channel="msedge",
            headless=False,
            viewport={"width": 1280, "height": 900},
        )
        try:
            page = context.pages[0] if context.pages else context.new_page()
            apply_cookies(context, cookie_file)
            page.goto(url, wait_until="domcontentloaded")
            ensure_login(page)
            log("浏览器已直接打开表单页面")

            if target:
                wait = (target - datetime.datetime.now()).total_seconds()
                if wait > 0:
                    log(f"等待 {wait:.1f} 秒，到点自动填写并提交...")
                    time.sleep(wait)

            log("到点刷新页面，开始识别输入框...")
            page.reload(wait_until="domcontentloaded")
            fill_answers(page, cfg, data_lines)
            click_submit(page, cfg)

            status, detail = check_result(page, cfg)
            if status is True:
                log(f"提交成功：{detail}")
                notify(cfg, "自动填写成功", detail, success=True)
            else:
                raise RuntimeError(f"提交结果未确认：{detail}")

        except Exception as exc:
            log(f"执行失败: {exc}", "ERROR")
            save_evidence(page, cfg, "error")
            notify(cfg, "自动填写失败", str(exc), success=False)
        finally:
            print("按回车关闭浏览器...")
            input()
            context.close()


if __name__ == "__main__":
    main()
