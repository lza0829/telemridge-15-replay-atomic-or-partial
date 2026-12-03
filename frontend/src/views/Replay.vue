<template>
  <div>
    <div class="page-head">
      <div>
        <h1>补传窗</h1>
        <p>断线积压的待补行，按窗口策略推送并落回执。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel" v-if="data">
      <p class="msg">补传窗秒：{{ data.replay_window_sec }} · 待补 {{ data.pending.length }} 条</p>
      <div class="row">
        <label
          >端编号
          <input v-model.number="deviceId" type="number" min="1" />
        </label>
        <button @click="push">推送补传</button>
      </div>
      <p class="msg" :class="{ err }">{{ msg }}</p>
      <table>
        <thead>
          <tr>
            <th>端</th>
            <th>序</th>
            <th>载荷</th>
            <th>态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.pending" :key="r.id">
            <td>{{ r.device_name }}</td>
            <td>{{ r.seq }}</td>
            <td>{{ r.payload }}</td>
            <td><span class="tag warn">{{ r.status }}</span></td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";

const data = ref(null);
const deviceId = ref(1);
const msg = ref("");
const err = ref(false);

async function load() {
  data.value = await api.get("/补传窗");
}
async function push() {
  err.value = false;
  try {
    const r = await api.post("/补传窗/推送", { device_id: deviceId.value });
    msg.value = `已推送 ${r.sent} 条`;
    await load();
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
onMounted(load);
</script>
