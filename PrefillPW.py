# utf-8
"""
腾讯文档收集表 - 通用预填脚本（Playwright）

用途：
- 表单未开放填写时，先扫描页面上的输入控件，生成 prefill.json 模板；
- 用户编辑 prefill.json 的 answer 字段，提前填好各类型题目答案；
- 到点后重新加载页面，把预填答案自动写回并提交。

用法:
    python PrefillPW.py --scan     # 扫描题目并生成/更新 prefill.json
    python PrefillPW.py            # 按 prefill.json 的答案到点自动填写并提交
"""
import sys
import json
import re
import datetime
import importlib
from pathlib import Path

from playwright.sync_api import sync_playwright

base = importlib.import_module("AutoFillPW")

SCAN_JS = r"""() => {
  const selectors = [
    'textarea',
    'input[type="text"]', 'input:not([type])',
    'input[type="number"]', 'input[type="date"]',
    'select',
    '[contenteditable="true"]',
    '[role="radio"]', '[role="checkbox"]', '[role="combobox"]',
    '[class*="radio-option"]', '[class*="checkbox-option"]'
  ];
  const nodes = [];
  const seen = new Set();
  selectors.forEach(sel => {
    document.querySelectorAll(sel).forEach(el => {
      if (!seen.has(el)) { seen.add(el); nodes.push(el); }
    });
  });
  const visible = el => {
    const r = el.getBoundingClientRect();
    const st = getComputedStyle(el);
    return r.width > 0 && r.height > 0 && st.visibility !== 'hidden' && st.display !== 'none';
  };
  const clean = s => (s || '').replace(/\s+/g, ' ').trim();
  const kindOf = el => {
    const tag = el.tagName.toLowerCase();
    const type = clean(el.getAttribute('type')).toLowerCase();
    const role = clean(el.getAttribute('role')).toLowerCase();
    const cls = clean(String(el.className || '')).toLowerCase();
    if (tag === 'textarea' || el.getAttribute('contenteditable') === 'true') return 'text';
    if (type === 'radio' || role === 'radio' || cls.includes('radio')) return 'radio';
    if (type === 'checkbox' || role === 'checkbox' || cls.includes('checkbox')) return 'checkbox';
    if (tag === 'select' || role === 'combobox') return 'select';
    if (type === 'date' || /日期|date/i.test(el.getAttribute('placeholder') || '')) return 'date';
    if (type === 'number') return 'number';
    return 'text';
  };
  const labelOf = el => {
    const q = el.closest('[class*="question"], [class*="item"], label');
    let txt = q ? clean(q.innerText) : '';
    if (!txt) txt = clean(el.getAttribute('placeholder') || el.getAttribute('aria-label') || el.innerText);
    return txt.slice(0, 120);
  };
  return nodes.filter(visible).map((el, i) => {
    const kind = kindOf(el);
    const parent = el.parentElement || el;
    const options = ['radio', 'checkbox', 'select'].includes(kind)
      ? Array.from(parent.querySelectorAll('[class*="option"], label, option'))
          .map(o => clean(o.innerText || o.textContent))
          .filter(Boolean).slice(0, 20)
      : [];
    return {
      'index': i,
      'kind': kind,
      'label': labelOf(el),
      'placeholder': clean(el.getAttribute('placeholder')),
      'text': clean(el.innerText).slice(0, 80),
      'options': options
    };
  });
}"""

KIND_SELECTORS = {
    "text": 'textarea, input[type="text"], input:not([type]), input[type="number"], input[type="date"], [contenteditable="true"]',
    "date": 'input[type="date"]',
    "number": 'input[type="number"]',
    "radio": '[role="radio"], input[type="radio"], [class*="radio-option"]',
    "checkbox": '[role="checkbox"], input[type="checkbox"], [class*="checkbox-option"]',
    "select": 'select, [role="combobox"]',
}

ANY_FIELD_SELECTOR = (
    'textarea[placeholder], input[placeholder], select, '
    '[contenteditable="true"], '
    '[role="radio"], [role="checkbox"], [role="combobox"]'
)


def wait_for_any_field(page, cfg, timeout_seconds=None):
    timeout = timeout_seconds if timeout_seconds is not None else int(cfg["input_timeout"])
    try:
        page.wait_for_selector(ANY_FIELD_SELECTOR, state="visible", timeout=timeout * 1000)
        base.log("已检测到输入控件")
        return True
    except Exception:
        base.log(f"等待 {timeout}s 仍未检测到输入控件，表单可能尚未渲染", "WARN")
        return False


def scan_fields(page):
    fields = page.evaluate(SCAN_JS)
    counters = {}
    for field in fields:
        kind = field.get("kind", "text")
        counters[kind] = counters.get(kind, 0)
        field["index_in_kind"] = counters[kind]
        counters[kind] += 1
        field.setdefault("answer", "")
    return fields


def field_key(field):
    return (field.get("kind", "text"), field.get("index_in_kind", 0))


def write_template(path, url, fields):
    old_answers = {}
    if path.exists():
        try:
            old = json.loads(path.read_text(encoding="utf-8"))
            for field in old.get("fields", []):
                old_answers[field_key(field)] = field.get("answer", "")
        except Exception as exc:
            base.log(f"读取已有 prefill.json 失败，将重新生成: {exc}", "WARN")

    for field in fields:
        field["answer"] = old_answers.get(field_key(field), "")

    payload = {
        "form_url": url,
        "generated_at": datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "说明": "请在每个字段的 answer 中填入答案；radio/checkbox/select 可填选项文字，checkbox 多个选项用逗号分隔。",
        "fields": fields,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    base.log(f"已生成预填模板: {path}，共 {len(fields)} 个字段")


def answer_list(value):
    if isinstance(value, list):
        return [str(v).strip() for v in value if str(v).strip()]
    text = str(value or "").strip()
    if not text:
        return []
    return [part.strip() for part in text.replace("，", ",").split(",") if part.strip()]


def locate(page, field):
    kind = field.get("kind", "text")
    selector = KIND_SELECTORS.get(kind, KIND_SELECTORS["text"])
    return page.locator(selector).nth(field.get("index_in_kind", 0))


def apply_answers(page, data):
    applied = 0
    for field in data.get("fields", []):
        answers = answer_list(field.get("answer"))
        if not answers:
            continue
        kind = field.get("kind", "text")
        try:
            if kind in ("text", "date", "number"):
                el = locate(page, field)
                el.fill(answers[0])
            elif kind == "radio":
                page.get_by_text(answers[0], exact=False).last.click()
            elif kind == "checkbox":
                for answer in answers:
                    page.get_by_text(answer, exact=False).last.click()
            elif kind == "select":
                el = locate(page, field)
                try:
                    el.select_option(label=answers[0])
                except Exception:
                    page.get_by_text(answers[0], exact=False).last.click()
            else:
                base.log(f"跳过未知类型字段: {field.get('label', '')}", "WARN")
                continue
            applied += 1
        except Exception as exc:
            base.log(f"填写失败 [{kind}] {field.get('label', '')}: {exc}", "ERROR")

    base.log(f"预填完成，成功写入 {applied} 个字段")

    for field in data.get("fields", []):
        if field.get("kind") not in ("text", "date", "number") or not answer_list(field.get("answer")):
            continue
        try:
            actual = locate(page, field).input_value()
            expected = answer_list(field["answer"])[0]
            if actual.strip() != expected.strip():
                base.log(f"校验失败 {field.get('label', '')}: 期望 {expected!r}，实际 {actual!r}", "ERROR")
                raise RuntimeError("预填校验失败，已停止提交")
        except RuntimeError:
            raise
        except Exception as exc:
            base.log(f"校验异常 {field.get('label', '')}: {exc}", "WARN")
    base.log("预填校验通过")


def main():
    cfg = base.load_config()
    log_dir = base.resolve_path(cfg["log_dir"])
    log_dir.mkdir(parents=True, exist_ok=True)
    setattr(base, "log_dir", log_dir)
    setattr(base, "log_file", log_dir / f"prefill_{datetime.datetime.now():%Y%m%d}.log")

    url = base.get_form_url(cfg)
    scan_url = str(cfg.get("scan_url") or url)
    cookie_file = base.resolve_path(cfg["cookie_file"])
    profile_dir = base.resolve_path(cfg["profile_dir"])
    prefill_path = base.resolve_path(cfg.get("prefill_file", "prefill.json"))
    scan_mode = "--scan" in sys.argv or not prefill_path.exists()

    if not scan_mode:
        try:
            old = json.loads(prefill_path.read_text(encoding="utf-8"))
            if old.get("form_url") and old.get("form_url") != url:
                print("检测到 prefill.json 的表单地址和当前不一致，将自动重新扫描。")
                scan_mode = True
            elif not old.get("fields"):
                print("检测到 prefill.json 没有字段，将自动重新扫描。")
                scan_mode = True
        except Exception:
            scan_mode = True

    base.log(f"提交地址: {url}")
    base.log(f"扫描地址: {scan_url}")
    base.log(f"预填文件: {prefill_path}")

    target = None
    if not scan_mode:
        ch = input("是否定时提交？(y/n，直接回车为立即提交): ").strip().lower()
        s = None
        if ch == "y":
            s = input("输入执行时间 (格式 YYYY-MM-DD HH:MM:SS): ")
        elif re.match(r"^\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}$", ch):
            print("检测到直接输入了时间，已按定时提交处理。")
            s = ch
        if s:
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
            base.apply_cookies(context, cookie_file)
            page.goto(scan_url if scan_mode else url, wait_until="domcontentloaded")
            base.ensure_login(page)

            if scan_mode:
                wait_for_any_field(page, cfg)
                fields = scan_fields(page)
                if not fields:
                    base.log("当前页面未识别到输入控件：表单可能尚未渲染，请配置 scan_url 为预览页，或稍后再扫描", "WARN")
                write_template(prefill_path, scan_url, fields)
                print(f"请编辑 {prefill_path} 中每个字段的 answer，然后重新运行：")
                print("python PrefillPW.py")
                input("按回车关闭浏览器...")
                return

            data = json.loads(prefill_path.read_text(encoding="utf-8"))
            fields = data.get("fields", [])
            if not fields:
                raise RuntimeError("prefill.json 没有任何字段，请等表单开放后重新运行 --scan 生成模板")
            if not any(answer_list(field.get("answer")) for field in fields):
                raise RuntimeError("prefill.json 中所有 answer 都是空的，请先编辑答案再运行")
            base.log(f"预填模板校验通过：{len(fields)} 个字段")

            if target:
                wait = (target - datetime.datetime.now()).total_seconds()
                if wait > 0:
                    base.log(f"已设置定时：{target:%Y-%m-%d %H:%M:%S}，开始校准刷新")
                    base.timed_reload(page, target)
                    base.log("校准完成，已在到点完成刷新")
                else:
                    base.log("目标时间已过，立即刷新")
                    page.reload(wait_until="domcontentloaded")
            else:
                # 立即提交：字段已出现就不刷新
                if not wait_for_any_field(page, cfg, timeout_seconds=1.0):
                    page.reload(wait_until="domcontentloaded")

            wait_for_any_field(page, cfg)
            apply_answers(page, data)
            base.click_submit(page, cfg)

            status, detail = base.check_result(page, cfg)
            if status is True:
                base.log(f"提交成功：{detail}")
                base.notify(cfg, "预填提交成功", detail, success=True)
            else:
                raise RuntimeError(f"提交结果未确认：{detail}")

        except Exception as exc:
            base.log(f"执行失败: {exc}", "ERROR")
            base.save_evidence(page, cfg, "prefill_error")
            base.notify(cfg, "预填提交失败", str(exc), success=False)
        finally:
            print("按回车关闭浏览器...")
            input()
            context.close()


if __name__ == "__main__":
    main()
