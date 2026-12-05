# 文档解析模块（RAG 预处理）· MVP

[English](README_EN.md) · [变更记录](CHANGELOG.md) · [审计报告](AUDIT_REPORT.md)

面向「文件解析 → 人工审核 → 导出」的文档解析模块。

- **格式**：PDF、图片、Word（.docx/.doc）、Excel（.xlsx/.xls）
- **解析引擎**：PDF/图片 → MinerU v4；Word → python-docx 混合；Excel → openpyxl；旧格式 → MinerU
- **问题处理**：S1 去章 + S2–S7 + S11 结构重组 + S8 质检；按需 S9/S10/S12
- **工作流**：多文件上传 → 手动入队解析（5 路并行）→ 待审核 → 逐块 diff → 已审核 → 导出
- **前端**：列表搜索/筛选/排序；待解析/对比预览内联缩放拖拽；驳回/删除；逐块 diff

> 方案：[`docs/方案与计划.md`](docs/方案与计划.md) · 运维：[`docs/实施手册.md`](docs/实施手册.md) · 复盘：[`docs/总结报告.md`](docs/总结报告.md)  
> **三合一 Word**：[`docs/文档解析模块_交付文档.docx`](docs/文档解析模块_交付文档.docx)

## 使用（Web）

1. 拖拽/多选上传 → 列表可**搜索、筛选、排序**。
2. 选中「**待解析**」→ 右侧预览**原件**（PDF/图片逐页图；**.docx/.xlsx 结构 HTML**；滚轮缩放 · 拖拽 · 双击重置）→「开始解析」或「全部入队解析」。
3. 「待审核/已审核」→ 左右对比预览区均支持**滚轮缩放、按住拖拽、双击重置**；可「**驳回（重置待解析）**」或列表批量删除；「新标签页全屏」= 仅解析 Markdown。
4. AI 修复采纳/还原 → 确认已审核 → 导出。

## 启动

```powershell
git clone https://github.com/tang20535410/doc-pars.git
cd doc-pars
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\scripts\start-web.ps1
# 或 backend 下: python -m uvicorn app:app --host 127.0.0.1 --port 8020
```

浏览器：http://127.0.0.1:8020（静态资源更新后请 Ctrl+F5）

## CLI 批量

```powershell
python scripts/batch_parse_dir.py "G:\path\to\folder"
python scripts/batch_parse_dir.py "G:\path\to\folder" --workers 1
```

## 安全加固（v0.3）

- 配置 API Token 后，`/storage` 的 `previews/`、`processed/` 同样需要鉴权；原件走 `/api/docs/{id}/original`，`raw/` 走 `/api/assets/`
- 单文件上传默认 ≤200MB；单文档同时仅允许一个 queued/running 作业
- 可选 API Token：在 `settings.local.json` 加 `"api_token": "你的密钥"`，前端首次会提示输入
- AI 修复 API 须 `confirm_ai: true`；连通性检查默认不再每次打 MinerU（`?live=true` 才实测）

## 已知约束

- MinerU 单文件 ≤200MB / ≤200 页；数据上云，涉密件须本地 MinerU。
- 浏览器**不能原生内嵌** Office 原件（无内置渲染引擎）。**.docx/.xlsx** 待解析/已解析均用服务端生成的**结构 HTML** 预览（段落/表格；待解析不含 MinerU 内嵌图 OCR）；**.doc/.xls** 旧格式仅下载。
- 去章为推测填充，须人工核对。

## 测试与数据安全

运行 `python -m pytest -q`；GitHub Actions 执行编译、回归测试、JavaScript 语法检查与依赖审计。云端 OCR 和 AI 修复会传输文档内容，须取得授权；默认仅监听本机，不建议直接暴露公网。待审核 AI 修改默认阻止审核及导出，强制确认需承担相应数据质量风险。实际识别准确率、Windows 服务管理及外部 API 联调需独立验证。
