<template>
  <div>
    <div class="page-head">
      <div>
        <h1>补传窗</h1>
        <p>断线积压的待补行，按补传辰立批推送；本窗唯一口径为「整批原子」；一笔确定性失败则整批回滚。</p>
      </div>
      <button class="secondary" :disabled="loading" @click="refreshTwoFrames">
        {{ loading ? "读取中…" : "刷新两帧对拍" }}
      </button>
    </div>

    <div class="panel" v-if="data">
      <div class="row" style="justify-content: space-between">
        <p class="msg" style="margin: 0">
          补传窗秒：{{ data.replay_window_sec }} · 待补 {{ data.pending_count }} 条 ·
          全局残留指纹 <span class="mono fp">{{ data.fingerprint }}</span>
        </p>
        <span class="tag ok">口径：{{ modeLabel }}</span>
      </div>
      <p class="msg rule-hint">
        稳定失败判定：载荷含
        <code v-for="m in markers" :key="m" class="marker-code">{{ m }}</code>
        的待补行判云端失败；其余全部成功（无随机失败）。混合批至少造一笔带标记即可。
      </p>
      <div class="device-fp-row">
        <span v-for="d in data.by_device" :key="d.device_id" class="device-fp">
          {{ d.device_name }} #{{ d.device_id }}：待补 {{ d.count }} · 指纹
          <span class="mono">{{ d.fp }}</span>
        </span>
      </div>
      <div class="row push-row">
        <label
          >推送端编号（补传辰挂此端）
          <input v-model.number="deviceId" type="number" min="1" />
        </label>
        <button :disabled="pushing" @click="push">{{ pushing ? "推送收口中…" : "推送补传" }}</button>
        <span class="msg" v-if="frameNote" :class="{ err: frameBad }">{{ frameNote }}</span>
      </div>
      <p class="msg" :class="{ err }" v-if="errMsg">{{ errMsg }}</p>
    </div>

    <div class="panel receipt" v-if="receipt">
      <div class="row receipt-head">
        <strong>补传辰回执</strong>
        <span class="tag" :class="outcomeClass(receipt.outcome)">{{ outcomeLabel(receipt.outcome) }}</span>
        <span class="mono chen">{{ receipt.chen }}</span>
        <span class="tag">端 {{ receipt.device_name }} #{{ receipt.device_id }}</span>
        <span class="tag">口径 {{ receipt.mode }}</span>
      </div>
      <p class="msg receipt-msg">{{ receipt.message }}</p>
      <div class="kv-grid">
        <div class="kv"><b>{{ receipt.total }}</b><span>批内待补</span></div>
        <div class="kv"><b class="ok-text">{{ receipt.committed }}</b><span>实际提交</span></div>
        <div class="kv"><b class="bad-text">{{ receipt.failed_n }}</b><span>确定性失败</span></div>
        <div class="kv">
          <b :class="deltaClass(receipt.backlog.delta)">{{ signed(receipt.backlog.delta) }}</b>
          <span>积压差（{{ receipt.backlog.before }}→{{ receipt.backlog.after }}）</span>
        </div>
        <div class="kv">
          <b :class="deltaClass(receipt.acks.delta)">{{ signed(receipt.acks.delta) }}</b>
          <span>回执增量（{{ receipt.acks.before }}→{{ receipt.acks.after }}）</span>
        </div>
        <div class="kv">
          <b :class="fpMatch ? 'ok-text' : 'bad-text'">{{ fpMatch ? "指纹一致" : "指纹变化" }}</b>
          <span>残留 {{ receipt.pre.count }}→{{ receipt.post.count }} 条</span>
        </div>
      </div>
      <div class="seq-lines">
        <p class="msg">
          预计/实际成功子集序：
          <span class="mono ok-text">{{ receipt.success_seqs.length ? receipt.success_seqs.join(", ") : "—" }}</span>
        </p>
        <p class="msg">
          失败子集序：
          <span class="mono bad-text">{{ receipt.failed_seqs.length ? receipt.failed_seqs.join(", ") : "—" }}</span>
        </p>
        <p class="msg mono" v-for="f in receipt.failed" :key="f.id">
          ✗ 序{{ f.seq }}（行#{{ f.id }}「{{ f.payload }}」）：{{ f.reason }}
        </p>
        <p class="msg mono">
          推送前指纹 {{ receipt.pre.fp }} → 推送后残留指纹 {{ receipt.post.fp }}
        </p>
      </div>
    </div>

    <div class="panel" v-if="data">
      <table>
        <thead>
          <tr>
            <th>端</th>
            <th>序</th>
            <th>载荷</th>
            <th>失败标记</th>
            <th>态</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="r in data.pending" :key="r.id">
            <td>{{ r.device_name }}</td>
            <td>{{ r.seq }}</td>
            <td>{{ r.payload }}</td>
            <td>
              <span v-if="markerOf(r.payload)" class="tag bad">可失败·{{ markerOf(r.payload) }}</span>
              <span v-else class="tag ok">可成功</span>
            </td>
            <td><span class="tag warn">{{ r.status }}</span></td>
          </tr>
          <tr v-if="!data.pending.length">
            <td colspan="5" class="msg" style="text-align: center">当前无待补行（空补对照可直接推送）</td>
          </tr>
        </tbody>
      </table>
    </div>

    <div class="panel">
      <div class="page-head" style="margin-bottom: 0.5rem">
        <div>
          <h2 style="font-size: 1.05rem; margin: 0">补传辰批次账（持久化，冷加载/切端不丢）</h2>
          <p style="margin: 0.15rem 0 0">每一次推送立一个辰；原子回滚批次同样留账，回执核不会出现成功子集回执行。</p>
        </div>
        <button class="secondary" :disabled="loading" @click="load">重读批次</button>
      </div>
      <table>
        <thead>
          <tr>
            <th>补传辰</th>
            <th>端</th>
            <th>口径</th>
            <th>结果</th>
            <th>总/成/败</th>
            <th>失败序</th>
            <th>残留指纹 前→后</th>
            <th>时间</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="b in batches" :key="b.id">
            <td class="mono chen" :title="b.chen">{{ b.chen }}</td>
            <td>{{ b.device_name }} #{{ b.device_id }}</td>
            <td><span class="tag">{{ b.mode }}</span></td>
            <td><span class="tag" :class="outcomeClass(b.outcome)">{{ outcomeLabel(b.outcome) }}</span></td>
            <td class="mono">{{ b.total }} / {{ b.committed }} / {{ b.failed_n }}</td>
            <td class="mono bad-text">{{ b.failed_seqs_list?.length ? b.failed_seqs_list.join(",") : "—" }}</td>
            <td class="mono fp-small">{{ b.pre_fp }}→{{ b.post_fp }}</td>
            <td class="mono">{{ b.at }}</td>
          </tr>
          <tr v-if="!batches.length">
            <td colspan="8" class="msg" style="text-align: center">尚无补传批次</td>
          </tr>
        </tbody>
      </table>
    </div>
  </div>
</template>

<script setup>
import { computed, onMounted, ref } from "vue";
import { api } from "../api";

const data = ref(null);
const batches = ref([]);
const deviceId = ref(1);
const receipt = ref(null);
const errMsg = ref("");
const pushing = ref(false);
const loading = ref(false);
const frameNote = ref("");
const frameBad = ref(false);
const frameFps = ref([]);

const markers = computed(() => data.value?.fail_markers || ["补传失败", "失败", "云拒", "REPLAY_FAIL", "坏帧"]);
const modeLabel = computed(() => (data.value?.commit_mode === "atomic" ? "整批原子（互斥唯一）" : data.value?.commit_mode || "atomic"));
const fpMatch = computed(() => receipt.value && receipt.value.pre.fp === receipt.value.post.fp);

function markerOf(payload) {
  const p = payload || "";
  return markers.value.find((m) => p.includes(m)) || null;
}
function outcomeClass(o) {
  if (o === "committed") return "ok";
  if (o === "rolled_back") return "bad";
  return "warn";
}
function outcomeLabel(o) {
  if (o === "committed") return "整批收口·已提交";
  if (o === "rolled_back") return "整批回滚·未提交";
  if (o === "empty") return "空补·无待补";
  return o;
}
function signed(n) {
  return n > 0 ? `+${n}` : String(n);
}
function deltaClass(n) {
  return n === 0 ? "mute-text" : n > 0 ? "ok-text" : "bad-text";
}

async function load() {
  loading.value = true;
  try {
    const [w, b] = await Promise.all([api.get("/补传窗"), api.get("/补传窗/批次")]);
    data.value = w;
    batches.value = b;
    return w.fingerprint;
  } finally {
    loading.value = false;
  }
}

async function refreshTwoFrames() {
  errMsg.value = "";
  frameNote.value = "";
  try {
    const fp1 = await load();
    const fp2 = await load();
    frameFps.value = [fp1, fp2];
    frameBad.value = fp1 !== fp2;
    frameNote.value =
      fp1 === fp2
        ? `连续两帧残留集合指纹一致（${fp2}），无帧间合并/跳变`
        : `两帧指纹不一致：${fp1} → ${fp2}，需排查帧间状态`;
  } catch (e) {
    errMsg.value = String(e.message || e);
  }
}

async function push() {
  if (pushing.value) return;
  pushing.value = true;
  errMsg.value = "";
  receipt.value = null;
  frameNote.value = "";
  try {
    const r = await api.post("/补传窗/推送", { device_id: deviceId.value });
    receipt.value = r;
    await load();
  } catch (e) {
    errMsg.value = String(e.message || e);
  } finally {
    pushing.value = false;
  }
}

onMounted(load);
</script>
