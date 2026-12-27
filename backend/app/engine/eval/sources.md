# 下一批入库资料建议

> 2026-12-27 已按本清单下载并入库 4 个知识库（含 PostgreSQL 16/17 全本 PDF），题集见 `datasets/`。

先用四类资料各建一个新库，暂不重建当前 16 个库，以便保留旧证据绑定。每组两份资料放在同一个库，检索时才会同时遇到相似版本。以下是下载建议，本次未入库。

| 建议库名 | 官方来源 | 文件选择与用途 |
|---|---|---|
| 高校差旅制度 | 浙江师范大学 [2021 版](https://sxxy.zjnu.edu.cn/_upload/article/files/99/cc/6b831be0406bbeaaa0210276e8c0/65d7e2c7-7809-4dca-b644-9d4f04a25c9b.pdf) 和 [2024 版](https://cwc.zjnu.edu.cn/_upload/article/files/85/37/10a0764641328d70dfa2fe106740/d946e055-bd90-42cc-9ea4-505b52cce4eb.pdf) | 两份 PDF，保留文号及附件，比较同一学校不同修订版的审批、住宿及交通条款。题目明确指定版本。 |
| 企业年报 | [华为历年年报](https://www.huawei.com/cn/annual-report) | 下载 2023、2024 两份中文完整年报 PDF，测试年度、表头、单位和业务口径。注意同一年度的数据可能也出现在次年报告的对照列。 |
| 技术文档 | [PostgreSQL 官方手册](https://www.postgresql.org/docs/) | 选 16 和 17 的 A4 PDF，各取一份。全文较长，初次也可只把同一主题的 [16 版 MERGE](https://www.postgresql.org/docs/16/sql-merge.html) 和 [17 版 MERGE](https://www.postgresql.org/docs/17/sql-merge.html) 保存成 HTML，避免同时录入相同章节和全本。 |
| 多跳检索论文 | ACL Anthology [HotpotQA](https://aclanthology.org/D18-1259/) 和 [MuSiQue](https://aclanthology.org/2022.tacl-1.31/) | 各下载论文 PDF，比较证据标注方式、问题构造方法和单段捷径。不需要下载训练集。 |

建议文件名带机构、主题和版本，例如 `浙江师范大学_差旅费管理办法_2024_浙师财字2号.pdf`。若文件名未进入检索正文，模型可能无法仅靠文段区分版本。首次入库后抽查一处相似条款、一张跨页表格和一个带版本号的标题，再决定是否扩大规模。
