<template>
  <div>
    <div class="page-head">
      <div>
        <h1>急抛钮</h1>
        <p>紧急清空在缓与待补，不作正常背压路径。</p>
      </div>
    </div>
    <div class="panel">
      <button class="danger" @click="drop">执行急抛</button>
      <p class="msg" :class="{ err }">{{ msg }}</p>
    </div>
  </div>
</template>

<script setup>
import { ref } from "vue";
import { api } from "../api";
const msg = ref("");
const err = ref(false);
async function drop() {
  err.value = false;
  try {
    const r = await api.post("/急抛钮", {});
    msg.value = `已抛 ${r.dropped} 条`;
  } catch (e) {
    err.value = true;
    msg.value = String(e.message || e);
  }
}
</script>
