<template>
  <div class="shell">
    <aside class="rail">
      <div class="brand">遥测脊</div>
      <p class="brand-sub">上行入缓 · 背压稀样 · 断线补传 · 回执对读</p>
      <nav class="nav">
        <RouterLink
          v-for="item in nav"
          :key="item.to"
          :to="item.to"
          :class="{ active: route.path === item.to }"
        >
          {{ item.label }}
        </RouterLink>
      </nav>
    </aside>
    <main class="main">
      <RouterView />
    </main>
  </div>
</template>

<script setup>
import { useRoute } from "vue-router";

const route = useRoute();
const nav = [
  { to: "/端名册", label: "端名册" },
  { to: "/入缓条", label: "入缓条" },
  { to: "/背压骨", label: "背压骨" },
  { to: "/稀样骨", label: "稀样骨" },
  { to: "/补传窗", label: "补传窗" },
  { to: "/水位读", label: "水位读" },
  { to: "/回执核", label: "回执核" },
  { to: "/断线签", label: "断线签" },
  { to: "/半缓途", label: "半缓途" },
  { to: "/急抛钮", label: "急抛钮" },
  { to: "/策略页", label: "策略页" },
  { to: "/对读脊", label: "对读脊" },
];
</script>
