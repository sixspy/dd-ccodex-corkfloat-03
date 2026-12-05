/* corkfloat-03 · 干度核验页（冲坯水分未干禁入浮选槽）
 * 边二落库分岔：湿坯先记候槽簿，干度确认后由浮选入槽事务切正。
 * 可入槽标志 slot_enterable 全部来自 /api/dry/board 服务端口径，页面不自行推断。
 */
const ViewDryDesk = {
  props: ["canWrite"],
  data() {
    return {
      board: { blanks: [], tickets: [], waiting: [], threshold_pct: 14.0, lock_key: "干度入槽锁" },
      dt: { ticket_code: "", blank_id: null, moisture_pct: 18.0, note: "" },
      err: "",
      msg: "",
      busy: false,
    };
  },
  computed: {
    enterableCount() {
      return (this.board.blanks || []).filter((b) => b.slot_enterable).length;
    },
    wetCount() {
      return (this.board.blanks || []).filter((b) => b.dry_status === "未干").length;
    },
  },
  async mounted() {
    await this.reload();
  },
  methods: {
    async reload() {
      try {
        const r = await CorkApi.dryBoard();
        this.board = r.data || r;
        if (!this.dt.blank_id && this.board.blanks.length) {
          const first = this.board.blanks.find((b) => b.slot_enterable) || this.board.blanks[0];
          this.dt.blank_id = first.id;
        }
        this.err = "";
      } catch (e) {
        this.err = e.message;
      }
    },
    badgeClass(status) {
      if (status === "已干") return "badge badge-dry";
      if (status === "未干" || status === "候干") return "badge badge-wet";
      if (status === "已确认") return "badge badge-wait";
      if (status === "已切正") return "badge badge-dry";
      return "badge badge-muted";
    },
    async submitTicket() {
      if (!this.canWrite || this.busy) return;
      this.err = "";
      this.msg = "";
      if (!this.dt.ticket_code.trim()) {
        this.err = "请填写干度核验票号（DRY-....）";
        return;
      }
      if (!this.dt.blank_id) {
        this.err = "请选择冲坯批次";
        return;
      }
      this.busy = true;
      try {
        const r = await CorkApi.dryTicket(this.dt);
        if (r.dry) {
          this.msg = `干度核验票 ${r.ticket.ticket_code}：水分 ${r.ticket.moisture_pct}% 判「已干」，可在浮选页切正入槽。`;
        } else {
          this.msg = `干度核验票 ${r.ticket.ticket_code}：水分 ${r.ticket.moisture_pct}% 判「未干」，已记入候槽簿（${r.wait ? r.wait.wait_code : ""}），禁止入浮选槽。`;
        }
        this.dt.ticket_code = "";
        this.dt.note = "";
        await this.reload();
      } catch (e) {
        this.err = e.message;
      } finally {
        this.busy = false;
      }
    },
  },
  template: `
  <div>
    <div class="panel gate-banner">
      <h2>冲坯干度核验</h2>
      <p class="gate-line">
        主链路闸口：<strong>冲坯水分未干禁入浮选槽</strong>。
        干度以冲坯区实测水分率为准，≤ <strong>{{ board.threshold_pct }}</strong>% 判「已干」；
        未干坯先入<strong>候槽簿</strong>，干度确认前不生成入槽主登记，确认后由浮选页在
        争用键「<strong>{{ board.lock_key }}</strong>」临界区内切正入槽。
      </p>
      <div class="stat-row">
        <span class="stat-pill">可入槽 {{ enterableCount }}</span>
        <span class="stat-pill stat-pill-wet">未干 {{ wetCount }}</span>
        <span class="stat-pill">候槽簿 {{ (board.waiting || []).length }}</span>
      </div>
    </div>

    <div class="cols-2">
      <div class="panel">
        <h2>干度核验票</h2>
        <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
          一票一测；结论由服务端按实测水分重算，客户端自报「已干/可入槽」不生效。
        </p>
        <div class="form-row"><label>核验票号</label>
          <input v-model="dt.ticket_code" :disabled="!canWrite" placeholder="DRY-...." />
        </div>
        <div class="form-row"><label>冲坯批次</label>
          <select v-model.number="dt.blank_id" :disabled="!canWrite">
            <option v-for="b in board.blanks" :key="b.id" :value="b.id">
              #{{ b.id }} {{ b.batch_code }}（{{ b.dry_status || '未核验' }}<template v-if="b.moisture_pct != null"> · {{ b.moisture_pct }}%</template>）
            </option>
          </select>
        </div>
        <div class="form-row"><label>实测水分率 %</label>
          <input type="number" step="0.1" min="0" max="100" v-model.number="dt.moisture_pct" :disabled="!canWrite" />
        </div>
        <div class="form-row"><label>备注</label>
          <input v-model="dt.note" :disabled="!canWrite" placeholder="冲坯区实测/复测" />
        </div>
        <button class="btn" :disabled="!canWrite || busy" @click="submitTicket">
          {{ busy ? '提交中…' : '提交干度核验票' }}
        </button>
        <p v-if="msg" class="ok-msg">{{ msg }}</p>
        <p v-if="err" class="err">{{ err }}</p>
      </div>

      <div class="panel">
        <h2>候槽簿（湿坯分岔账）</h2>
        <p style="font-size:.85rem;color:#5a6b60;margin-bottom:.6rem">
          边二落库分岔：候槽簿不是正式槽账；状态「已切正」后才回填浮选运行主行。
        </p>
        <table class="data">
          <thead><tr><th>候槽号</th><th>批次</th><th>水分</th><th>状态</th><th>切正主行</th></tr></thead>
          <tbody>
            <tr v-for="w in board.waiting" :key="w.id" :class="{ 'row-wet': w.status === '候干' }">
              <td>{{ w.wait_code }}</td>
              <td>{{ w.batch_code }}</td>
              <td>{{ w.moisture_pct }}%</td>
              <td><span :class="badgeClass(w.status)">{{ w.status }}</span></td>
              <td>{{ w.run_id || '—' }}</td>
            </tr>
            <tr v-if="!board.waiting.length"><td colspan="5" style="color:#7a8a80">候槽簿暂无记录</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <div class="panel">
      <h2>冲坯干度台账（可入槽口径 · 服务端计算）</h2>
      <table class="data">
        <thead>
          <tr><th>id</th><th>批次</th><th>最新核验票</th><th>实测水分</th><th>干度结论</th><th>候槽状态</th><th>入槽判定</th></tr>
        </thead>
        <tbody>
          <tr v-for="b in board.blanks" :key="b.id" :class="{ 'row-wet': b.dry_status === '未干' }">
            <td>{{ b.id }}</td>
            <td>{{ b.batch_code }}</td>
            <td>{{ b.dry_ticket_code || '—' }}</td>
            <td>{{ b.moisture_pct == null ? '未测' : b.moisture_pct + '%' }}</td>
            <td><span :class="badgeClass(b.dry_status)">{{ b.dry_status }}</span></td>
            <td>{{ b.wait_status || '—' }}</td>
            <td>
              <span v-if="b.slot_enterable" class="badge badge-dry">可入槽</span>
              <span v-else-if="b.has_active_run" class="badge">已在槽 {{ b.active_run_code }}</span>
              <span v-else class="badge badge-wet">未干/未核 · 禁入</span>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
  `,
};
