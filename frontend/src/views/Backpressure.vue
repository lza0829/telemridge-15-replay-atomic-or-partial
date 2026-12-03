<template>
  <div>
    <div class="page-head">
      <div>
        <h1>背压骨</h1>
        <p>硬水位之上：丢弃 / 拒收 / 降采样，三选一。</p>
      </div>
      <button class="secondary" @click="load">刷新</button>
    </div>
    <div class="panel" v-if="pol">
      <div class="row">
        <label
          >背压模式
          <select v-model="mode">
            <option>丢弃</option>
            <option>拒收</option>
            <option>降采样</option>
          </select>
        </label>
        <button @click="save">保存背压</button>
      </div>
      <p class="msg">当前：{{ pol.backpressure }} · 硬水位 {{ pol.hard_water }} · 软水位 {{ pol.soft_water }}</p>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
  </div>
</template>

<script setup>
import { onMounted, ref } from "vue";
import { api } from "../api";

const pol = ref(null);
const mode = ref("丢弃");
const msg = ref("");
const err = ref(false);

async function load() {
  pol.value = await api.get("/背压骨");
  mode.value = pol.value.backpressure;
}
async function save() {
  err.value = false;
  try {
    pol.value = await api.post("/策略页", { backpressure: mode.value });
    msg.value = "已保存";
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
onMounted(load);
</script>
