<template>
  <div>
    <div class="page-head">
      <div>
        <h1>稀样骨</h1>
        <p>背压为降采样时，每 N 条留 1 条入缓。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel" v-if="pol">
      <div class="row">
        <label
          >稀样间隔 N
          <input v-model.number="n" type="number" min="1" />
        </label>
        <button @click="save">保存稀样</button>
        <button class="secondary" @click="setMode">切到降采样背压</button>
      </div>
      <p class="msg">当前 N={{ pol.downsample_n }} · 背压={{ pol.backpressure }}</p>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";

const pol = ref(null);
const n = ref(3);
const msg = ref("");
const err = ref(false);

async function load() {
  pol.value = await api.get("/稀样骨");
  n.value = pol.value.downsample_n;
}
async function save() {
  err.value = false;
  try {
    pol.value = await api.post("/策略页", { downsample_n: n.value });
    msg.value = "已保存稀样间隔";
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
async function setMode() {
  pol.value = await api.post("/策略页", { backpressure: "降采样", downsample_n: n.value });
  msg.value = "背压已切降采样";
}
onMounted(load);
</script>
