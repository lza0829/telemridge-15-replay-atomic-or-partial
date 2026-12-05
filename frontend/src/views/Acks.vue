<template>
  <div>
    <div class="page-head">
      <div>
        <h1>回执核</h1>
        <p>云端回执与缓冲序对账。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel">
      <div class="row">
        <label>端编号<input v-model.number="form.device_id" type="number" min="1" /></label>
        <label>序<input v-model.number="form.seq" type="number" min="1" /></label>
        <label>云端引用<input v-model="form.cloud_ref" /></label>
        <button @click="ack">登记回执</button>
      </div>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
    <div class="panel">
      <table>
        <thead>
          <tr>
            <th>端</th>
            <th>序</th>
            <th>云端引用</th>
            <th>补传辰</th>
            <th>时间</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="a in rows" :key="a.id">
            <td>{{ a.device_name }}</td>
            <td>{{ a.seq }}</td>
            <td>{{ a.cloud_ref }}</td>
            <td class="mono chen-cell" :title="a.chen || ''">{{ a.chen || "单笔登记" }}</td>
            <td class="mono">{{ a.at }}</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import { onMounted, reactive, ref } from "vue";
import { api } from "../api";
const rows = ref([]);
const form = reactive({ device_id: 1, seq: 1, cloud_ref: "云回" });
const msg = ref("");
const err = ref(false);
async function load() {
  rows.value = await api.get("/回执核");
}
async function ack() {
  err.value = false;
  try {
    await api.post("/回执核", { ...form });
    msg.value = "回执已登记";
    await load();
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
onMounted(load);
</script>
