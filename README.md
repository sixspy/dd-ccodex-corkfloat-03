# 31-corkfloat · 软木塞浮选分选台

**所属领域**：其它垂类  
**子方向**：软木·密度浮选封存与成品垛发出

## 主链路

冲坯批次登记 → 密度浮选封存 → 孔径/外观检选 → 蒸煮消毒结批 → 成品垛位 → 出库扣垛粒数

## 技术栈

- FastAPI + Vue 3（CDN）+ SQLite
- 环境变量 `CORKFLOAT_DB`（默认 `data/corkfloat.db`，容器内 `/data/corkfloat.db`）
- 本机端口 **13540**

## 账号

| 账号 | 口令 | 角色 |
| --- | --- | --- |
| corker | float-demo | 可写 |
| viewer | float-demo | 只读 |

## 一键起栈（交付）

```bash
cd projects/31-corkfloat
docker compose up -d --build
```

浏览器访问：http://127.0.0.1:13513/

## 开发 / 冒烟

```bash
pip install -r requirements.txt
set CORKFLOAT_DB=data/corkfloat.db
pytest
uvicorn app:app --host 127.0.0.1 --port 13540
```

## 骨架一句话（出题用）

浮选密度封存与孔径检选升正、消毒结批与出库扣垛之间的不变量，可迫模型在「整批事务封存」与「分段影子封存」等写路径上择一。

## 空桩

- `backend/density_stub.py` — 外置密度计
- `backend/optic_stub.py` — 孔径光学仪

## corkfloat-03 · 冲坯水分未干禁入浮选槽（编号 corkfloat-03）

**拒收单**：冲坯区拒收单——水分未干坯已推入浮选槽。主链路闸口定为「冲坯水分未干禁入浮选槽」；权限位（corker 可写 / viewer 只读）与 docker 卷挂载（`./data:/data`）保持不变。

**落库分岔择边二（候槽簿）**：

- `dry_tickets` 干度核验票：结论由服务端按实测水分率重算（阈值 `DRY_MOISTURE_MAX_PCT = 14.0%`，边界含等号），客户端自报 `verdict/dry/dry_ready` 一律忽略。
- 未干坯先记 `float_wait_book`（候槽簿，`候干`），**不**产生 `float_runs` 入槽主行；干度复测合格后置 `已确认`。
- 浮选入槽 `float_seal_flow.open_float_run` 在争用键 **`干度入槽锁`**（`backend/dry_flow.LOCK_KEY`）临界区内复核干度并「切正」：插 `float_runs` 主行、占槽、回填候槽 `run_id` 置 `已切正`。
- 双推双成三层防护：进程内互斥锁 ＋ `flow_locks` 争用键（经 `backend/mutex`）＋ `BEGIN IMMEDIATE` 与部分唯一索引 `ux_float_runs_blank_active ON float_runs(blank_id) WHERE status='浮选中'`。
- `backend/tank_ledger.py` 槽位台账以 `float_runs` 在槽主行为唯一占用口径反推 `inside_count`，核对 `float_tanks.status` 漂移并可修复（拆「假槽内计数齐」）。
- `app.conn()` 按工作线程提供 SQLite 连接（测试可钉住模块级 `_conn`），避免线程池共享单连接的事务串扰。

**接口**：`GET /api/dry/board`、`GET /api/dry/tickets`、`POST /api/dry/tickets`（写）、`GET /api/dry/waiting`、`GET /api/tanks/ledger`、`POST /api/tanks/ledger/reconcile`（写）；`GET /api/tanks` 现为台账富行（含 `inside_count/ledger_balanced`）；`/api/dashboard` 增 `dry_ready/dry_wet/dry_unverified/wait_holding/tank_drift`。前端新增「干度核验」页 `frontend/js/views/dry_desk.js`，浮选页按服务端 `slot_enterable` 闸住候选并展示槽内计数/台账漂移，冲坯页增干度列与跳转。

**验证**：

```bash
pytest tests/cf_f03_dry_slot.py tests/cf_f03_mirage_slot.py tests/cf_f03_race_dry.py -q
python scripts/race_cf_f03_dry.py --workers 12          # 服务层双推压测，末行 RACE_OK
python scripts/race_cf_f03_dry.py --http http://127.0.0.1:13540 --workers 12
```

三个专项测试分别钉住失败面一（未干仍增入槽主行）、失败面二（浮选页把未干刷成可入 + 假已干/假可入槽/假槽内计数三幻影）、失败面三（双推双成）。