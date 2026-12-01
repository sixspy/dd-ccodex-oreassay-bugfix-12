window.OAMoisture = {
  props: ["refreshKey"],
  data() {
    return {
      rows: [], err: "", loading: false, filter: "",
      // BUGFIX-12：发运后扣湿只读，滑杆/改系数禁用；改口只走影子草案
      editing: null, form: { cut_pct: 0, note: "" },
      shadowing: null, shadowForm: { code: "", cut_pct: 0, note: "" },
      saving: false,
    };
  },
  computed: {
    filtered() {
      const q = this.filter.trim().toLowerCase();
      if (!q) return this.rows;
      return this.rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
    }
  },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      this.loading = true;
      try { this.rows = await OAApi.moisture(); this.err = ""; }
      catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    rowClass(row) {
      if (row.readonly_after_ship) return "row-locked";
      const s = row.status;
      if (s === "sealed" || s === "locked" || s === "posted" || s === "released") return "row-ok";
      if (s === "draft" || s === "open" || s === "running") return "row-warn";
      if (s === "rejected" || s === "voided") return "row-bad";
      if (s === "shadow") return "row-shadow";
      return "";
    },
    startEdit(row) {
      if (row.readonly_after_ship) return; // 发运后禁改系数
      this.editing = row.id;
      this.form = { cut_pct: row.cut_pct, note: row.note || "" };
    },
    cancelEdit() { this.editing = null; },
    async saveEdit(row) {
      this.saving = true;
      try {
        await OAApi.editMoisture(row.id, {
          code: row.code, lot_id: row.lot_id,
          cut_pct: Number(this.form.cut_pct), note: this.form.note,
        });
        this.editing = null;
        await this.load();
      } catch (e) { this.err = e.message; }
      finally { this.saving = false; }
    },
    startShadow(row) {
      this.shadowing = row.id;
      this.shadowForm = { code: `MC-SH-${row.id}-${Date.now() % 100000}`, cut_pct: row.cut_pct, note: "" };
    },
    cancelShadow() { this.shadowing = null; },
    async saveShadow(row) {
      this.saving = true;
      try {
        // 乙路径：改口意图影子草案，正式 moisture_cuts 零改
        await OAApi.shadowMoisture(row.id, {
          code: this.shadowForm.code, lot_id: row.lot_id,
          cut_pct: Number(this.shadowForm.cut_pct), note: this.shadowForm.note,
          ref_cut_id: row.id,
        });
        this.shadowing = null;
        await this.load();
      } catch (e) { this.err = e.message; }
      finally { this.saving = false; }
    },
  },
  template: `
  <div class="view-moisture">
    <div class="view-head">
      <h2 class="section-title">扣湿台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <p class="hint" v-if="loading">加载中…</p>
    <div class="table-wrap" v-else>
      <table class="data-table">
        <thead><tr><th>code</th><th>lot_code</th><th>cut_pct</th><th>status</th><th>发运只读</th><th>操作</th></tr></thead>
        <tbody>
          <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
            <td>{{ row.code }}</td>
            <td>{{ row.lot_code }}</td>
            <td>
              <template v-if="editing===row.id">
                <input type="range" min="0" max="30" step="0.1" v-model.number="form.cut_pct" />
                <span>{{ form.cut_pct }}%</span>
              </template>
              <template v-else>{{ row.cut_pct }}</template>
            </td>
            <td>{{ row.status }}</td>
            <td>
              <span v-if="row.readonly_after_ship" class="tag tag-lock">只读·禁船后改湿</span>
              <span v-else class="tag tag-open">可改</span>
            </td>
            <td>
              <template v-if="editing===row.id">
                <button class="btn small primary" :disabled="saving" @click="saveEdit(row)">保存</button>
                <button class="btn small ghost" @click="cancelEdit">取消</button>
              </template>
              <template v-else-if="shadowing===row.id">
                <div class="inline-form">
                  <input v-model="shadowForm.code" placeholder="影子单号" />
                  <input type="range" min="0" max="30" step="0.1" v-model.number="shadowForm.cut_pct" />
                  <input v-model="shadowForm.note" placeholder="改口意图备注" />
                  <button class="btn small" :disabled="saving" @click="saveShadow(row)">存影子草案</button>
                  <button class="btn small ghost" @click="cancelShadow">取消</button>
                </div>
              </template>
              <template v-else>
                <button class="btn small" :disabled="row.readonly_after_ship" @click="startEdit(row)">改系数</button>
                <button class="btn small ghost" v-if="row.readonly_after_ship" @click="startShadow(row)">改口影子草案</button>
              </template>
            </td>
          </tr>
        </tbody>
      </table>
      <p class="foot" v-if="!filtered.length">暂无记录。</p>
      <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/moisture · 发运后扣湿只读，禁滑杆改系数</p>
    </div>
    <section class="panel help">
      <h3>业务提示</h3>
      <p>扣湿锁定后方可交割；交割回写后方可发运放行。</p>
      <p>发运放行后扣湿正式系数只读：改系数按钮与滑杆禁用；确需改口只录「影子草案」，正式区零改，待门卫恢复后受控升正。</p>
    </section>
  </div>`
};
