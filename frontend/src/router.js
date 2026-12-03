import { createRouter, createWebHistory } from "vue-router";
import Devices from "./views/Devices.vue";
import Ingest from "./views/Ingest.vue";
import Backpressure from "./views/Backpressure.vue";
import Downsample from "./views/Downsample.vue";
import Replay from "./views/Replay.vue";
import Watermark from "./views/Watermark.vue";
import Acks from "./views/Acks.vue";
import Disconnect from "./views/Disconnect.vue";
import Half from "./views/Half.vue";
import ForceDrop from "./views/ForceDrop.vue";
import Policy from "./views/Policy.vue";
import Verify from "./views/Verify.vue";

const routes = [
  { path: "/", redirect: "/端名册" },
  { path: "/端名册", component: Devices, meta: { title: "端名册" } },
  { path: "/入缓条", component: Ingest, meta: { title: "入缓条" } },
  { path: "/背压骨", component: Backpressure, meta: { title: "背压骨" } },
  { path: "/稀样骨", component: Downsample, meta: { title: "稀样骨" } },
  { path: "/补传窗", component: Replay, meta: { title: "补传窗" } },
  { path: "/水位读", component: Watermark, meta: { title: "水位读" } },
  { path: "/回执核", component: Acks, meta: { title: "回执核" } },
  { path: "/断线签", component: Disconnect, meta: { title: "断线签" } },
  { path: "/半缓途", component: Half, meta: { title: "半缓途" } },
  { path: "/急抛钮", component: ForceDrop, meta: { title: "急抛钮" } },
  { path: "/策略页", component: Policy, meta: { title: "策略页" } },
  { path: "/对读脊", component: Verify, meta: { title: "对读脊" } },
];

export default createRouter({
  history: createWebHistory(),
  routes,
});
