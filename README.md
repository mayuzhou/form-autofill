# 文档收集表 · 自动填写工具

一个基于 Playwright 的腾讯文档收集表（问卷）自动填写工具，提供图形界面和一键提交能力，支持定时提交、结果校验和失败留证。

## 功能特性

- 图形界面（Tkinter）可视化操作，无需改代码
- 自动扫描题目，生成预填输入框
- 支持文本、数字、日期、单选、多选、下拉等题型
- 定时提交：到点自动刷新并校准刷新耗时，准点触发
- 提交前逐题校验，提交后回读页面文本判断结果
- 失败自动截图、保存页面文本、写日志
- 声音提示 + 企业微信机器人通知（可选）
- 复用浏览器登录态，扫码登录一次即可

## 环境要求

- Windows 系统（依赖 `winsound` 与 `channel="msedge"`）
- Python 3.8 及以上
- Microsoft Edge 浏览器（Windows 自带，无需额外下载 Chromium）

## 安装

```bash
pip install -r requirements.txt
```

> 脚本使用系统 Edge（`channel="msedge"`），因此**无需**执行 `playwright install` 下载浏览器。

## 使用方式

### 方式一：图形界面（推荐）

双击 `启动应用.bat`，或命令行执行：

```bash
python App.py
```

操作步骤：

1. 在「表单设置」中填入收集表地址（扫描地址默认与表单地址一致）；
2. 点击「登录（扫码）」，在弹出的 Edge 中完成腾讯文档扫码/快捷登录；
3. 点击「扫描题目」自动识别题目；
4. 在生成的输入框里填好答案；
5. 如需定时，勾选「定时提交」并设置日期和时间；
6. 点击「开始提交」。

### 方式二：命令行（AutoFillPW.py）

适用于题目顺序固定、答案简单的场景：

1. 在 `config.json` 的 `form_url` 填入表单地址（或使用 `request.txt` 的 Referer 自动识别）；
2. 新建 `data.txt`，按题目顺序每行写一条答案；
3. 运行：

```bash
python AutoFillPW.py
```

### 方式三：命令行预填（PrefillPW.py）

适用于表单尚未开放、需要提前准备答案的场景：

1. 扫描题目生成模板：

```bash
python PrefillPW.py --scan
```

2. 编辑生成的 `prefill.json`，在每个字段的 `answer` 中填答案（多选用逗号分隔）；
3. 到点自动填写并提交：

```bash
python PrefillPW.py
```

## 配置文件说明（config.json）

| 配置项 | 说明 |
| --- | --- |
| `form_url` | 收集表填写地址 |
| `scan_url` | 扫描题目的地址（默认同 `form_url`，有预览页可单独填） |
| `data_file` | 命令行版的数据文件（每行一条答案） |
| `cookie_file` | 登录 Cookie 文件（扫码登录后自动生成） |
| `profile_dir` | 浏览器持久化目录（保存登录态） |
| `prefill_file` | 预填模板文件 |
| `submit_button_text` | 提交按钮文字（默认「提交」，会忽略空格差异） |
| `confirm_button_text` | 确认按钮文字（默认「确认」） |
| `success_keywords` | 判定提交成功的关键词 |
| `failure_keywords` | 判定提交失败的关键词 |
| `screenshot_on_failure` | 失败时是否截图留证 |
| `sound_alert` | 是否声音提示 |
| `webhook_url` | 企业微信机器人通知地址（可选，留空则不通知） |
| `log_dir` | 日志输出目录 |

## 注意事项

- 请勿将 `qqdoc_cookies.json` 等登录凭证文件分享给他人。
- 请遵守表单/问卷平台的使用规则，仅用于个人合法用途。
- 首次使用前请先点击「登录（扫码）」保存登录态。
