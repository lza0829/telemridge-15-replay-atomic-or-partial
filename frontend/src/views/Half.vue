<template>
  <div>
    <div class="page-head">
      <div>
        <h1>半缓途</h1>
        <p>半截入缓在途：可收口提交或回退。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel">
      <div class="row">
        <label>端编号<input v-model.number="deviceId" type="number" min="1" /></label>
        <label>载荷<input v-model="payload" /></label>
        <button @click="start">开始半缓</button>
      </div>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
    <div class="panel">
      <table>
        <thead>
          <tr>
            <th>编号</th>
            <th>端</th>
            <th>载荷</th>
            <th>态</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="h in rows" :key="h.id">
            <td>{{ h.id }}</td>
            <td>{{ h.device_name }}</td>
            <td>{{ h.payload }}</td>
            <td><span class="tag">{{ h.status }}</span></td>
            <td class="row" v-if="h.status === '进行中'">
              <button @click="finish(h.id, true)">收口提交</button>
              <button class="secondary" @click="finish(h.id, false)">回退</button>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";
const rows = ref([]);
const deviceId = ref(1);
const payload = ref("半缓样");
const msg = ref("");
const err = ref(false);
async function load() {
  rows.value = await api.get("/半缓途");
}
async function start() {
  err.value = false;
  try {
    const r = await api.post("/半缓途/开始", { device_id: deviceId.value, payload: payload.value });
    msg.value = `半缓 #${r.half_id} 进行中`;
    await load();
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
async function finish(id, commit) {
  err.value = false;
  try {
    const r = await api.post("/半缓途/收口", { half_id: id, commit });
    msg.value = JSON.stringify(r);
    await load();
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
onMounted(load);
</script>
