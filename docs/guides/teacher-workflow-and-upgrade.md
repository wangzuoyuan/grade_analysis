# 教师操作指南与旧库升级恢复手册

本文面向日常使用本应用的班主任与任课教师，以及负责版本升级与备份恢复的维护者。覆盖 `main` 分支（迁移链头 `0033`）已交付的全部 A–F 能力。

---

## 一、教师路径 1：班主任与任课学情追踪闭环

> **目标**：在同一口径下完成「选考试 → 核对变化 → 关注与跟进 → 固定起点复查 → 预警评价反馈」。

1. **选择范围与考试（成绩分析）**
   - 班主任进入「班主任工作台 → 成绩分析」，教学侧进入「教学工作台 → 成绩分析」。
   - 默认按本学年与当前班级加载；**同名异日考试通过根考试事件键区分**，不会混并。
   - **缺考与零分**：缺考显示「—」并屏蔽残留百分位/等级分；真实 `0` 分保留为有效实考成绩。
   - **多场比较**：保留雷达图并联动历次矩阵与单科趋势。不设置目标线时也可完整查看自然变化；如需跨线迁移分析，可在「目标线」面板按同一可比单位添加可选目标线。
2. **核对变化与关注队列**
   - 进入「首页 / 关注队列」或「教研回看」。首页计数与复查列表共用同一查询口径。
   - 系统仅输出可查证的变化事实（单场不误判趋势、单向改善不误报波动）。
   - 对需要跟进的学生创建干预记录并锁定起点基线（如某场考试的等级分、百分位或学籍名次）。
3. **固定起点复查**
   - 在「已建档跟进复查」中按原定基线回看后续可比考试。已改善的学生仍保留在复查名单中，便于确认成效；缺考或无后续可比考试会如实标注原因，不伪造变化值。
4. **轻量预警反馈与漏报抽查**
   - 在关注队列中可对每条提醒独立评价（`有用` / `重复` / `误报` / `数据有误` / `已撤回`），教师反馈与处置状态（打开/关闭/暂缓）分开保存。
   - 在「教研 → 预警有效性」可生成未提醒学生抽查批次，回看反馈分布与复查完成率。
5. **学生档案、家长预览、投屏隐私与打印**
   - 进入学生档案后，可切换教师报告、家长预览与投屏隐私模式。
   - 打印（浏览器打印或 `@media print`）时自动隐藏工具条与操作按钮；投屏时注意隐藏班主任私密谈话与非必要身份信息。

---

## 二、教师路径 2：逐卷小题讲评与订正闭环（无 AI 模型也能完整完成）

> **重要原则**：分值、名单与统计均由本地程序核算。**不配置任何 AI 模型或 API Key 时**，教师仍可通过「导入小题分 + 人工确认」完成全部讲评、个人失分清单、冻结订正、跨考试考点回看与考前作业关联。

1. **导入动态小题分（无需 AI）**
   - 进入「教学工作台 → 成绩分析 → 小题分析」，上传 `.xls` 或 `.xlsx` 小题分表（支持混合阅卷列、重名列）。
   - 核对预览中的学号/姓名匹配与暂缓行（`is_held` 暂缓核对行不会进入正式题单），确认导入。
2. **标注题目信息的三种并列路径**
   - **路径 A · 手工录入 / 确认（零模型）**：直接在共用核对页填写每题满分、分值证据、题号路径、参考答案与知识点并确认。
   - **路径 B · 外部 AI 通道（零应用内密钥）**：进入「双通道解析页 → 外部 AI 通道」，为本场生成去身份提示词（不含学生姓名、学号、成绩），粘贴或上传外部 AI 返回的 v1 JSON，经本地 Schema 校验预览后交回核对页人工确认。
   - **路径 C · 系统内视觉解析（需在「设置 → AI 模型管理」绑定并实测 `image_verified=true`）**：上传空白试卷 PDF 或图片及独立答案/评分细则，核对脱敏清单并勾选确认发送；返回候选仍为 `candidate` / `review`，**不会替教师自动确认**。
   - 两条 AI 通道使用同一份 D1 v1 JSON 契约，注入相同候选后经人工确认，本地核算出的讲评表、学生×题目矩阵与个人失分清单完全一致。
3. **本地讲评表、学生 × 题目矩阵与 CSV 导出**
   - 确认完成后，在「小题分析」查看班级讲评表与学生 × 题目矩阵（未导入/缺考/未知满分不计入得分率，满分不明不算得分率）。
   - 可导出同口径 CSV（含 BOM，保留真实 `0` 分与中文排除态说明）。
4. **个人失分题清单与冻结订正批次**
   - 从班级矩阵点击学生姓名或失分题数，或从「学生档案 → 历次考试明细」点击失分题入口，打开同一个个人失分题侧栏（默认显示「失分题」）。
   - 点击「布置订正」：预览应交名单（`personal_loss` 自动排除全对及无可判失分题的学生），确认后原子创建订正批次并**冻结每人布置时的题单快照**。
   - 作业提交状态（已交/缺交/请假）与逐题改对状态（待订正/已改对/仍错）严格分离，且绝不回写原考试成绩。
   - 若后续重新核分，系统先弹出差异核对弹窗，由教师确认同步后才递增快照版本并保留历史移出题目与既有已交状态。
5. **跨考试知识点追踪**
   - 在标准知识点目录确认各卷主/辅考点后，查看「班级/学生知识点矩阵」。
   - **未考查与零分严格区分**：某场考试未考查某知识点时显示「未考查」（不计 0 分、不拉低平均分）。
6. **考后按需关联考前作业**
   - 在试卷侧打开「关联考前作业」，支持纯人工勾选关联（无 AI），也支持绑定 `homework_link` 模型后批量生成脱敏建议。
   - 关联仅用于教研回看，**不根据是否交作业推断学生错因或掌握度**。

---

## 三、旧库升级、重复升级、一致性备份恢复与回退限制

### 1. 升级前准备（必做：正式库一致性备份）
1. **停止写入**：暂停 Web 入口、反向代理写入与后台任务，关闭所有后端数据库连接；不要在并发写入期间直接拷贝 `db.sqlite`。
2. **以只读方式对源库执行一致性备份并核验快照与配套资产**（将下方路径替换为你的实际目录；**绝不写入源库业务数据**；所有校验均为显式 `if ...: raise RuntimeError(...)`，不会在 `python -O` / `PYTHONOPTIMIZE=1` 下被跳过）：
   ```python
   import hashlib
   import json
   import shutil
   import sqlite3
   from datetime import datetime
   from pathlib import Path, PurePosixPath


   def _require(cond: bool, msg: str) -> None:
       if not cond:
           raise RuntimeError(msg)


   def _sha256(path: Path) -> str:
       h = hashlib.sha256()
       with path.open("rb") as f:
           for chunk in iter(lambda: f.read(1024 * 1024), b""):
               h.update(chunk)
       return h.hexdigest()


   SIDECARS = ("db.sqlite-wal", "db.sqlite-shm", "db.sqlite-journal")

   src_dir = Path("/path/to/data")
   src_db = src_dir / "db.sqlite"
   _require(src_db.is_file(), f"未找到源数据库: {src_db}")

   stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
   backup_dir = Path(f"/path/to/backups/pre-upgrade-{stamp}")
   backup_dir.mkdir(parents=True, exist_ok=False)
   dst_db = backup_dir / "db.sqlite"

   # 源库保持 mode=ro（绝不使用 immutable=1），通过 Path.resolve().as_uri() 正确百分号编码
   # %20、空格、?、# 等字符，由 SQLite backup API 复制包含活跃 WAL 已提交页的一致性快照。
   src = sqlite3.connect(src_db.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)
   try:
       dst = sqlite3.connect(str(dst_db))
       try:
           src.backup(dst)
       finally:
           dst.close()
   finally:
       src.close()

   for sidecar in SIDECARS:
       _require(not (backup_dir / sidecar).exists(), f"备份目录意外产生伴生文件: {sidecar}")

   # 仅对已关闭连接且确认无伴生文件的独立快照使用 mode=ro&immutable=1，
   # 避免只读打开 WAL 模式快照时重新生成 db.sqlite-wal / db.sqlite-shm。
   check = sqlite3.connect(dst_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
   try:
       _require(check.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "备份库 integrity_check 失败")
       _require(check.execute("PRAGMA foreign_key_check").fetchall() == [], "备份库存在外键约束错误")
       version = [row[0] for row in check.execute("SELECT version_num FROM alembic_version").fetchall()]
       _require(bool(version) and all(isinstance(v, str) and v for v in version), f"alembic_version 异常: {version}")
   finally:
       check.close()

   for sidecar in SIDECARS:
       _require(not (backup_dir / sidecar).exists(), f"只读校验后备份目录意外产生伴生文件: {sidecar}")

   # 同步备份配套目录资产（上传原件、导出文件等），拒绝符号链接并直接与源文件 SHA-256 逐一比对
   files: dict[str, str] = {"db.sqlite": _sha256(dst_db)}
   for name in ("raw", "homework_exports"):
       asset_src = src_dir / name
       if asset_src.is_dir():
           _require(not asset_src.is_symlink(), f"拒绝符号链接资产目录: {asset_src}")
           asset_dst = backup_dir / name
           shutil.copytree(asset_src, asset_dst, symlinks=True)
           for src_file in sorted(p for p in asset_src.rglob("*") if p.is_file() or p.is_symlink()):
               rel_in_asset = src_file.relative_to(asset_src)
               dst_file = asset_dst / rel_in_asset
               _require(not src_file.is_symlink() and not dst_file.is_symlink(), f"拒绝符号链接资产: {dst_file}")
               _require(dst_file.is_file(), f"缺少备份资产: {dst_file}")
               src_hash = _sha256(src_file)
               dst_hash = _sha256(dst_file)
               _require(dst_hash == src_hash, f"资产复制校验不一致: {dst_file}")
               files[(PurePosixPath(name) / PurePosixPath(*rel_in_asset.parts)).as_posix()] = dst_hash

   manifest = {
       "version": version,
       "created_at": datetime.now().isoformat(timespec="seconds"),
       "files": dict(sorted(files.items())),
   }
   manifest_path = backup_dir / "manifest.json"
   manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")

   print(f"BACKUP_OK dir={backup_dir} version={version} files={len(manifest['files'])}")
   ```
   > 源库处于 WAL 模式时，仅对已关闭的独立备份快照使用 `mode=ro&immutable=1`；源库本身始终使用 `mode=ro`，绝不能对源库加 `immutable=1`（否则会跳过活跃 WAL 中的已提交数据）。若源库目录权限不允许 `mode=ro` 创建 `-shm`，须先在**停写确认无进程连接**后将整个源目录（含 `db.sqlite`、`db.sqlite-wal`、`db.sqlite-shm`）完整复制到临时工作目录再执行上述备份脚本；不要忽略 `-wal` 只拷主文件。
3. **保存当前版本标识与核心表行数**：记录升级前 `SELECT version_num FROM alembic_version;` 及各核心表行数，留作升级后对账。

> **合成数据演练（仅限隔离测试库，严禁对正式库运行）**：仓库内的 `scripts/migration/rehearse_backup_restore.py` 用于 P7/D01 合成演练，其流程（脚本第 430、461 行）会**主动插入和删除成绩记录**以模拟上线后增量，只能指向独立 `.test-data/` 合成副本，**严禁对正式数据库运行**。

### 2. 执行升级与幂等核验
应用启动时 `ensure_app_schema()` 会自动先读 `alembic_version`，再按迁移链升级至 `head`（`0033`）：
- **禁止**在有版本的旧库上先跑 `create_all`。
- 手工升级与重复升级核验命令（必须在显式 `EXAM_TRACKER_DIR` 下执行）：
  ```bash
  cd backend
  EXAM_TRACKER_DIR=/path/to/data EXAM_TRACKER_BACKUP_DIR=/path/to/backups \
    alembic upgrade head
  # 重复执行一次，应无报错、业务行数零变化
  EXAM_TRACKER_DIR=/path/to/data EXAM_TRACKER_BACKUP_DIR=/path/to/backups \
    alembic upgrade head
  ```
- 核对：
  - `PRAGMA integrity_check;` → `ok`
  - `PRAGMA foreign_key_check;` → 空结果集
  - 核心表行数（`academic_year`、`score_fact`、`homework_assignment`、`homework_submission`、`ws_student_note` 等）与升级前 100% 一致；旧版 `homework_type` 批次原样保留，`content` 为 `NULL`。

### 3. 恢复步骤（先验备、后切换、全程保留原库与 WAL）
1. **停写并关闭后端进程**，确认没有任何进程持有 `db.sqlite`。
2. **在全新暂存目录还原并完整核验备份**（此时**不要触碰或删除**现有生产目录及其 `-wal`/`-shm`）：
   - 将一致性备份中的 `manifest.json`、`db.sqlite` 及配套目录资产（如 `raw/`、`homework_exports/`）复制到全新的 `/path/to/data-restored-staging`，确保暂存目录中不存在任何旧的 `-wal`/`-shm`/`-journal` 伴生文件。
   - 执行下方核验脚本，逐一核对 `manifest.json` 记录的全部 SHA-256 摘要（缺失、篡改、路径越界、符号链接或多出未登记文件都会抛出异常），再以 `mode=ro&immutable=1` 打开已关闭且无伴生文件的暂存快照核验 `PRAGMA integrity_check`、`PRAGMA foreign_key_check` 与 `alembic_version`（全部校验在 `python -O` / `PYTHONOPTIMIZE=1` 下同样强制生效）：
   ```python
   import hashlib
   import json
   import shutil
   import sqlite3
   from pathlib import Path, PurePosixPath


   def _require(cond: bool, msg: str) -> None:
       if not cond:
           raise RuntimeError(msg)


   def _sha256(path: Path) -> str:
       h = hashlib.sha256()
       with path.open("rb") as f:
           for chunk in iter(lambda: f.read(1024 * 1024), b""):
               h.update(chunk)
       return h.hexdigest()


   SIDECARS = ("db.sqlite-wal", "db.sqlite-shm", "db.sqlite-journal")

   backup_dir = Path("/path/to/backups/pre-upgrade-YYYYMMDD-HHMMSS")
   staging_dir = Path("/path/to/data-restored-staging")
   staging_dir.mkdir(parents=True, exist_ok=False)

   shutil.copytree(backup_dir, staging_dir, symlinks=True, dirs_exist_ok=True)
   staging_root = staging_dir.resolve()

   # 拒绝任何符号链接与遗留的 SQLite WAL/SHM/JOURNAL 伴生文件
   for entry in staging_dir.rglob("*"):
       _require(not entry.is_symlink(), f"暂存目录包含不允许的符号链接: {entry}")
   for sidecar in SIDECARS:
       _require(not (staging_dir / sidecar).exists(), f"暂存目录存在遗留伴生文件: {sidecar}")

   manifest_path = staging_dir / "manifest.json"
   _require(manifest_path.is_file(), f"缺少备份清单: {manifest_path}")
   manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
   _require(isinstance(manifest, dict), "备份清单格式必须为对象")

   expected_version = manifest.get("version")
   _require(
       isinstance(expected_version, list)
       and bool(expected_version)
       and all(isinstance(v, str) and v for v in expected_version),
       f"清单 version 字段无效: {expected_version}",
   )

   expected_files = manifest.get("files")
   _require(isinstance(expected_files, dict), "清单 files 字段必须为对象")
   _require("db.sqlite" in expected_files, "清单缺少 db.sqlite")
   _require("manifest.json" not in expected_files, "清单 files 不得包含 manifest.json 自身")

   for rel, expected_hash in expected_files.items():
       _require(isinstance(rel, str) and bool(rel), f"清单文件路径无效: {rel!r}")
       _require(isinstance(expected_hash, str) and bool(expected_hash), f"清单摘要无效: {rel}")
       pure = PurePosixPath(rel)
       _require(
           not pure.is_absolute() and ".." not in pure.parts and "\\" not in rel,
           f"清单包含越界或非法路径: {rel}",
       )
       target = staging_dir.joinpath(*pure.parts)
       _require(not target.is_symlink(), f"清单目标不得为符号链接: {rel}")
       _require(target.resolve().is_relative_to(staging_root), f"清单目标超出暂存目录: {rel}")
       _require(target.is_file(), f"暂存目录缺少清单文件: {rel}")
       actual_hash = _sha256(target)
       _require(actual_hash == expected_hash, f"SHA-256 校验失败: {rel}")

   actual_rels = {
       p.relative_to(staging_dir).as_posix()
       for p in staging_dir.rglob("*")
       if p.is_file()
   }
   unexpected = sorted(actual_rels - set(expected_files.keys()) - {"manifest.json"})
   _require(not unexpected, f"暂存目录存在未登记文件: {unexpected}")

   staged_db = staging_dir / "db.sqlite"
   # 已确认无任何伴生文件且无并发写入，使用 mode=ro&immutable=1 避免 WAL 模式生成新的伴生文件
   check = sqlite3.connect(staged_db.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)
   try:
       _require(check.execute("PRAGMA integrity_check").fetchall() == [("ok",)], "暂存库 integrity_check 失败")
       _require(check.execute("PRAGMA foreign_key_check").fetchall() == [], "暂存库存在外键约束错误")
       version = [row[0] for row in check.execute("SELECT version_num FROM alembic_version").fetchall()]
       _require(version == expected_version, f"版本不匹配: {version} != {expected_version}")
   finally:
       check.close()

   for sidecar in SIDECARS:
       _require(not (staging_dir / sidecar).exists(), f"只读校验后暂存目录意外产生伴生文件: {sidecar}")

   print(f"RESTORE_VERIFY_OK dir={staging_dir} version={version} files={len(expected_files)}")
   ```
3. **保留原库并原子切换**：将当前原数据目录（连同 `db.sqlite` 与 `-wal`/`-shm`/`-journal` 完整保留）重命名为带时间戳的归档目录（如 `/path/to/data-pre-restore-YYYYMMDD-HHMMSS`），再将已核验通过的暂存目录切换为正式目录。**切勿在确认备份可用与切换验收通过前删除原库或唯一可恢复的 WAL 文件。**
4. **启动应用并抽样验收**：核对成绩、作业与档案读取正常；确认无误后继续留存归档目录直至观察期结束。

### 4. 回退限制（请务必知悉）
- **升级后无新增业务数据时**：可执行 `alembic downgrade <目标版本>`（例如 `0022`）并确认外键检查为空、核心表数据完整。
- **升级后已产生新功能数据时（重要限制）**：降级到旧版 schema 会**移除**该版本之后新增的表与列（如 `ws_goal_line`、`ws_alert_feedback`、`ws_ai_model_connection`、`ws_paper_version`、`ws_homework_correction_item`、`ws_homework_kp_link` 等），新功能写入无法留在旧版数据库中。因此：
  - 回退前必须先对**升级后的新库**做一次一致性备份并导出增量数据；
  - 将回退表述为「带增量留存的受控回退」，不要宣称跨大版本无损热回退。

---

## 四、已知限制与非目标

- 首版面向教师个人使用，**不提供**学校多用户账号系统或学生端登录账号。
- 不开发「待复测知识点」；取消作业种类选择与自动分类（旧批次 `homework_type` 仅作历史说明保留）。
- 系统内视觉解析（D5）与考后作业 AI 关联（E3）的线上真实付费模型读图/分类效果未纳入 CI，需教师在配置自有密钥后人工实测验收。
- **多学年历史试卷修订限制（#19）**：当前 `item_confirmation.py` 的 6 个写入端点默认解析最新学年上下文，在多学年并存库中修订非最新学年的试卷会返回 `404`。
