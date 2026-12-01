window.OADashboard = {
  props: ["refreshKey"],
  data() { return { d: null, err: "" }; },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      try { this.d = await OAApi.dashboard(); this.err = ""; }
      catch (e) { this.err = e.message; }
    }
  },
  template: `
  <div class="view-dashboard">
    <h2 class="section-title">化验交割总览</h2>
    <div class="msg err" v-if="err">{{ err }}</div>
    <div class="grid-cards" v-if="d">
      <div class="stat" v-for="(v,k) in statMap" :key="k"><div class="k">{{ k }}</div><div class="v">{{ v }}</div></div>
    </div>
    <div class="panel" v-if="d && d.moisture_ship_drift > 0">
      <h3 class="drift-alert">发运后扣湿账实漂移（{{ d.moisture_ship_drift }} 笔）· 非全绿</h3>
      <table class="data-table">
        <thead><tr><th>lot_id</th><th>扣湿单</th><th>现系数</th><th>交割入账系数</th><th>settle_id</th></tr></thead>
        <tbody>
          <tr v-for="r in d.moisture_ship_drift_rows" :key="r.moisture_cut_id" class="row-bad">
            <td>{{ r.lot_id }}</td><td>{{ r.code }}</td>
            <td>{{ r.current_cut_pct }}</td><td>{{ r.settled_cut_pct }}</td><td>{{ r.settle_id }}</td>
          </tr>
        </tbody>
      </table>
    </div>
    <div class="panel ok" v-else-if="d">
      <h3>发运后扣湿只读闸</h3>
      <p>只读扣湿单 {{ d.moisture_readonly_after_ship }} 笔 · 账实漂移 {{ d.moisture_ship_drift }} 笔（零漂移方可全绿）。</p>
    </div>
    <div class="panel" v-if="d">
      <h3>业务骨架</h3>
      <p>{{ d.skeleton }}</p>
      <h3>H3 备择写路径</h3>
      <ul><li v-for="(h,i) in d.h3_candidates" :key="i">{{ h }}</li></ul>
      <h3>矿批状态分布</h3>
      <div class="grid-cards">
        <div class="stat" v-for="(v,k) in d.lots_by_status" :key="k">
          <div class="k">{{ k }}</div><div class="v">{{ v }}</div>
        </div>
      </div>
    </div>
  </div>`,
  computed: {
    statMap() {
      if (!this.d) return {};
      const d = this.d;
      return {
        "矿山": d.mines,
        "矿批": d.ore_lots,
        "已封样": d.samples_sealed,
        "待封样": d.samples_draft,
        "正式证": d.official_grade_certs,
        "扣湿锁定": d.moisture_locked,
        "交割回写": d.settle_posted,
        "发运放行": d.ship_released,
        "发运后只读扣湿": d.moisture_readonly_after_ship,
        "账实漂移": d.moisture_ship_drift,
        "在检批次": d.assay_running,
        "开放退样": d.open_rejects,
        "化验台": d.lab_benches,
      };
    },
  },
};
