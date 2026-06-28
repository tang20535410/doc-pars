# 文档解析模块（RAG 预处理）· MVP

面向「文件解析 → 人工审核 → 导出」的文档解析模块。

- **格式**：PDF、图片、Word（.docx/.doc）、Excel（.xlsx/.xls）
- **解析引擎**：PDF/图片 → MinerU v4；Word → python-docx 混合；Excel → openpyxl；旧格式 → MinerU
- **问题处理**：S1 去章 + S2–S7 + S11 结构重组 + S8 质检；按需 S9/S10/S12
- **工作流**：多文件上传 → 手动入队解析（5 路并行）→ 待审核 → 逐块 diff → 已审核 → 导出
- **前端**：列表搜索/筛选/排序；待解析/对比预览内联缩放拖拽；解析对比与删除

> 方案：[`docs/方案与计划.md`](docs/方案与计划.md) · 运维：[`docs/实施手册.md`](docs/实施手册.md) · 复盘：[`docs/总结报告.md`](docs/总结报告.md)  
> **三合一 Word**：[`docs/文档解析模块_交付文档.docx`](docs/文档解析模块_交付文档.docx)

## 使用（Web）

1. 拖拽/多选上传 → 列表可**搜索、筛选、排序**。
2. 选中「**待解析**」→ 右侧预览**原件**（PDF/图片内嵌；**滚轮缩放 · 拖拽 · 双击重置**）→「开始解析」或「全部入队解析」。
3. 「待审核」→ 左右对比预览区均支持**滚轮缩放、按住拖拽、双击重置**；「新标签页全屏」= 仅解析 Markdown。
4. AI 修复采纳/还原 → 确认已审核 → 导出；列表可批量删除。

## 启动

```powershell
cd "G:\ClaudeCode\user data\rag\doc-pars"
.\scripts\start-web.ps1
# 或 backend 下: python -m uvicorn app:app --host 127.0.0.1 --port 8020
```

浏览器：http://127.0.0.1:8020（静态资源更新后请 Ctrl+F5）

## CLI 批量

```powershell
python scripts/batch_parse_dir.py "G:\path\to\folder"
python scripts/batch_parse_dir.py "G:\path\to\folder" --workers 1
```

## 已知约束

- MinerU 单文件 ≤200MB / ≤200 页；数据上云，涉密件须本地 MinerU。
- Office 原件浏览器无法内嵌，待解析态提供下载链接。
- 去章为推测填充，须人工核对。
