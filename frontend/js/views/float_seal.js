/* corkfloat-03 · 浮选封存页（浮选入槽）
 * 入槽候选必须来自 /api/dry/board 的服务端口径 slot_enterable：
 * 未干/未核/已在槽的冲坯在选择器中禁用并标注「未干禁入」，页面不得自行把未干刷成可入。
 * 槽内计数取 /api/tanks 由 float_runs 主行反推的 inside_count，并可核对槽位台账漂移。
 */
const ViewFloatSeal = {
  props: ["canWrite"],
  data() {
    return {
      dryBlanks: [],
      tanks: [],
      seals: [],
      err: "",
      msg: "",
      fl: { run_code: "", blank_id: null, tank_id: 1 },
      sd: { seal_code: "", run_id: 0, measured_rd: 230, density_grade: "中档" },
      reconciling: false,
    };
  },
  async mounted() {
    await this.reload();
  },
  methods: {
    async reload() {
      try {
        const [db, t, s] = await Promise.all([
          CorkApi.dryBoard(),
          CorkApi.tanks(),
          CorkApi.json("/api/float/seals"),
        ]);
        const board = db.data || db;
        this.dryBlanks = board.blanks || [];
        this.tanks = t.items || [];
        this.seals = s.items || [];
        if (!this.fl.blank_id) {
          const ready = this.dryBlanks.find((b) => b.slot_enterable);
          this.fl.blank_id = ready ? ready.id : (this.dryBlanks[0] ? this.dryBlanks[0].id : null);
        }
        if (!this.fl.tank_id && this.tanks.length) this.fl.tank_id = this.tanks[0].id;
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    optionLabel(opt) {
      if (opt.slot_enterable) return "已干可入槽" + (opt.moisture_pct != null ? " · 水分 " + opt.moisture_pct + "%" : "");
      if (opt.has_active_run) return "已在槽 " + (opt.active_run_code || "");
      if (opt.dry_status === "未干") return "未干禁入" + (opt.moisture_pct != null ? " · 水分 " + opt.moisture_pct + "%" : "");
      return "干度未核验 · 禁入";
    },
    tankLabel(t) {
      if (t.inside_count > 0) return "在槽 " + t.inside_count + " 坯";
      return t.status === "待机" ? "待机" : "状态位:" + t.status;
    },
    async doFloat() {
      if (!this.canWrite) return;
      this.err = "";
      this.msg = "";
      try {
        const r = await CorkApi.floatRun(this.fl);
        this.sd.run_id = r.item?.id || r.id || this.sd.run_id;
        this.msg = "浮选入槽主登记已开（干度闸门通过，" + (r.item?.run_code || this.fl.run_code) + "）";
        this.fl.run_code = "";
        await this.reload();
      } catch (e) {
        this.err = e.message;
        await this.reload();
      }
    },
    async reconcileLedger() {
      if (!this.canWrite || this.reconciling) return;
      this.reconciling = true;
      this.err = "";
      try {
        const r = await CorkApi.tankReconcile({ repair: true });
        const data = r.data || r;
        this.msg = data.balanced
          ? "槽位台账已核对平账" + (data.repaired && data.repaired.length ? "，修复槽位：" + data.repaired.join("、") : "")
          : "槽位台账仍有漂移，请巡查";
        await this.reload();
      } catch (e) {
        this.err = e.message;
      } finally {
        this.reconciling = false;
      }
    },
    async doSeal() {
      if (!this.canWrite) return;
      try {
        await CorkApi.sealDraft(this.sd);
        this.msg = "密度封存草稿已记";
        await this.reload();
      } catch (e) {
        this.err = e.message;
      }
    },
    async finalize(sealId) {
      if (!this.canWrite) return;
      try {
        await CorkApi.sealFinal(sealId);
        this.msg = "密度已正式封存";
        await this.reload();
      } catch (e) {
        this.err = e.message;
      }
    },
  },
  template: `
  <div>
    <div class="panel gate-banner">
      <h2>浮选入槽 · 干度闸门</h2>
      <p class="gate-line">
        主链路：<strong>冲坯水分未干禁入浮选槽</strong>。下方候选只展示干度看板口径；
        标注「未干禁入」或「未核验」的冲坯不可选，服务端入槽事务会在「干度入槽锁」内再次复核，双推只成一次。
      </p>
      <table class="data">
        <thead><tr><th>冲坯</th><th>批次</th><th>实测水分</th><th>干度</th><th>入槽判定</th></tr></thead>
        <tbody>
          <tr v-for="b in dryBlanks" :key="b.id" :class="{ 'row-wet': !b.slot_enterable && !b.has_active_run }">
            <td>#{{ b.id }}</td>
            <td>{{ b.batch_code }}</td>
            <td>{{ b.moisture_pct == null ? '未测' : b.moisture_pct + '%' }}</td>
            <td>
              <span :class="b.dry_status === '已干' ? 'badge badge-dry' : (b.dry_status === '未干' ? 'badge badge-wet' : 'badge badge-muted')">{{ b.dry_status }}</span>
            </td>
            <td>
              <span v-if="b.slot_enterable" class="badge badge-dry">可入槽</span>
              <span v-else-if="b.has_active_run" class="badge">已在槽 {{ b.active_run_code }}</span>
              <span v-else class="badge badge-wet">未干禁入</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="cols-2">
      <div class="panel">
        <h2>浮选槽 · 槽位台账</h2>
        <table class="data">
          <thead><tr><th>槽号</th><th>目标密度</th><th>状态位</th><th>槽内计数</th><th>台账</th></tr></thead>
          <tbody>
            <tr v-for="t in tanks" :key="t.id">
              <td>{{ t.tank_code }}</td>
              <td>{{ t.target_density }}</td>
              <td><span class="badge">{{ t.status }}</span></td>
              <td><strong>{{ t.inside_count || 0 }}</strong></td>
              <td>
                <span v-if="t.ledger_balanced" class="badge badge-dry">平</span>
                <span v-else class="badge badge-wet" :title="'状态位 ' + t.status + ' 与主行反推 ' + t.derived_status + ' 不一致'">漂移</span>
              </td>
            </tr>
          </tbody>
        </table>
        <button class="btn ghost" style="margin-top:.7rem" :disabled="!canWrite || reconciling" @click="reconcileLedger">
          {{ reconciling ? '核对中…' : '核对并修平槽台账' }}
        </button>
        <div class="form-row" style="margin-top:.8rem"><label>运行号</label><input v-model="fl.run_code" :disabled="!canWrite" placeholder="FR-...." /></div>
        <div class="form-row"><label>冲坯（仅干度确认可入槽）</label>
          <select v-model.number="fl.blank_id" :disabled="!canWrite">
            <option v-for="opt in dryBlanks" :key="opt.id" :value="opt.id" :disabled="!opt.slot_enterable">
              #{{ opt.id }} {{ opt.batch_code }} · {{ optionLabel(opt) }}
            </option>
          </select>
        </div>
        <div class="form-row"><label>槽 id</label>
          <select v-model.number="fl.tank_id" :disabled="!canWrite">
            <option v-for="t in tanks" :key="t.id" :value="t.id" :disabled="(t.inside_count || 0) > 0">
              #{{ t.id }} {{ t.tank_code }} · {{ tankLabel(t) }}
            </option>
          </select>
        </div>
        <button class="btn" :disabled="!canWrite" @click="doFloat">开浮选（干度校验入槽）</button>
      </div>
      <div class="panel">
        <h2>密度封存</h2>
        <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">未封存密度则正式孔径检选不得升正。</p>
        <div class="form-row"><label>封存号</label><input v-model="sd.seal_code" :disabled="!canWrite" placeholder="FS-...." /></div>
        <div class="form-row"><label>运行 id</label><input type="number" v-model.number="sd.run_id" :disabled="!canWrite" /></div>
        <div class="form-row"><label>实测密度</label><input type="number" v-model.number="sd.measured_rd" :disabled="!canWrite" /></div>
        <div class="form-row"><label>密度档</label><input v-model="sd.density_grade" :disabled="!canWrite" /></div>
        <button class="btn ghost" :disabled="!canWrite" @click="doSeal">记封存草稿</button>
      </div>
    </div>
    <div class="panel">
      <h2>封存单</h2>
      <table class="data">
        <thead><tr><th>单号</th><th>密度</th><th>档</th><th>状态</th><th></th></tr></thead>
        <tbody>
          <tr v-for="s in seals" :key="s.id">
            <td>{{ s.seal_code }}</td><td>{{ s.measured_rd }}</td><td>{{ s.density_grade }}</td>
            <td>{{ s.sealed ? '已封存' : '草稿' }}</td>
            <td>
              <button v-if="!s.sealed" class="btn" :disabled="!canWrite" @click="finalize(s.id)">正式封存</button>
              <span v-else class="badge">完成</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-if="msg" class="ok-msg">{{ msg }}</p>
    <p v-if="err" class="err">{{ err }}</p>
  </div>
  `,
};
