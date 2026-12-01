window.OASettle = {
  props: ["refreshKey"],
  data() { return { rows: [], err: "", loading: false, filter: "" }; },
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
      try { this.rows = await OAApi.settle(); this.err = ""; }
      catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    rowClass(row) {
      const s = row.status;
      if (s === "posted") return "row-ok";
      if (s === "sealed" || s === "locked" || s === "released") return "row-ok";
      if (s === "draft" || s === "open" || s === "running") return "row-warn";
      if (s === "rejected" || s === "voided") return "row-bad";
      return "";
    },
    // BUGFIX-12：posted 干吨按发运前锁定扣湿一次性冻结，发运后系数只读不得改账
    ledgerNote(row) {
      return row.status === "posted" ? "入账口径已冻结·对账锚" : "";
    }
  },
  template: `
  <div class="view-settle">
    <div class="view-head">
      <h2 class="section-title">交割吨台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <p class="hint" v-if="loading">加载中…</p>
    <div class="table-wrap" v-else>
      <table class="data-table">
        <thead><tr><th>code</th><th>lot_code</th><th>dry_tonnes</th><th>payable_cu_t</th><th>status</th><th>口径</th></tr></thead>
        <tbody>
          <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
            <td>{{ row.code }}</td><td>{{ row.lot_code }}</td><td>{{ row.dry_tonnes }}</td><td>{{ row.payable_cu_t }}</td><td>{{ row.status }}</td><td>{{ ledgerNote(row) }}</td>
          </tr>
        </tbody>
      </table>
      <p class="foot" v-if="!filtered.length">暂无记录。</p>
      <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/settle</p>
    </div>
    <section class="panel help">
      <h3>业务提示</h3>
      <p>扣湿锁定后方可交割；交割干吨按当时锁定系数一次性冻结入账。</p>
      <p>交割回写后方可发运放行；发运后扣湿只读，正式系数零改，账实不得漂移。</p>
    </section>
  </div>`
};
