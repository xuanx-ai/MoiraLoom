<script setup lang="ts">
import { ref, computed, onMounted, nextTick, watch } from "vue";
import {
  House,
  ArrowRight,
  Plus,
  LogOut,
  MessagesSquare,
  Search,
  Send,
  Archive,
  Pause,
  Play,
  Clock3,
  Building2,
  FolderSearch,
  ArrowLeft,
  Radio,
  RefreshCw,
  NotebookText,
} from "@lucide/vue";
import City from "./City.vue";
type Option = { label: string; id: string; args_schema: string };
type Game = {
  game: string;
  seq: number;
  state: string;
  created: number;
  pause: number;
  generation: number;
  reason: string;
};
type View = Game & {
  incoming: string[];
  days: number[];
  width: number;
  rooms: Record<string, string>;
  after: number;
  options?: Option[];
  can_wait?: boolean;
  request_id: string;
  view_token: string;
  facts: {
    current_day: number;
    news: string;
    homes: {
      district: string;
      id: string;
      price: number;
      area: number;
      finish: string;
      age: number;
      commute: number;
      earliest_delivery_day: number;
    }[];
    offers: { buyer: string; home: string; amount: number }[];
    agreements: {
      home: string;
      state: string;
      author: string;
      signed: string[];
    }[];
  };
};
const user = ref<{ csrf: string; name: string; demo: boolean }>(),
  games = ref<Game[]>([]),
  v = ref<View>(),
  busy = ref(false),
  error = ref(""),
  notice = ref(""),
  signin = ref(true),
  name = ref(""),
  password = ref(""),
  invite = ref(""),
  page = ref(0);
const tab = ref(0),
  room = ref("私信 A"),
  draft = ref(""),
  filter = ref(""),
  query = ref(""),
  connected = ref(false),
  special = ref(""),
  extra = ref("");
const messages = ref<{ speaker: string; text: string; id: string }[]>([]),
  log = ref<HTMLElement>(),
  result = ref<{
    hits: { handle: string; subject: string; text: string }[];
    cursor: string;
  }>(),
  sources = ref<unknown>();
const labels: Record<string, string> = {
  READY: "等待你行动",
  RUNNING: "角色行动中",
  BLOCKED: "等待处理",
  PAUSED: "已暂停",
  ARCHIVED: "已归档",
  FINISHED: "已结束",
};
const errors: Record<string, string> = {
  LOGIN: "账号或密码不正确",
  SESSION: "登录已过期，请重新登录",
  INVITE: "邀请码无效或已过期",
  NAME: "账号已被使用",
  VIEW_CHANGED: "本轮已更新，请重新选择",
  STALE_STEP: "本轮已更新，请重新选择",
  WORLD_LIMIT: "游戏数量已达上限，请先归档旧游戏",
  QUEUE_FULL: "队列已满，请稍后重试",
  OWNER_BUSY: "另一局正在进行，请稍后再试",
  RATE_LIMIT: "尝试过于频繁，请稍后再试",
  NOT_AVAILABLE: "内容已更新或无权访问，请刷新",
  INVALID: "输入格式或行动参数不正确",
};
let stream: EventSource | undefined,
  base = "",
  revision = 0;
const rooms = computed(() => Object.entries(v.value?.rooms ?? {}));
const choices = computed(() => v.value?.options ?? []);
const sendOption = computed(() =>
  choices.value.find(
    (o) => o.label === room.value || o.label === "发布 " + room.value,
  ),
);
const other = computed(() =>
  choices.value.filter((o) => o.args_schema !== "comm.text.v1"),
);
const houses = computed(() =>
  v.value?.facts.homes.filter((h) =>
    (h.id + h.district + h.finish).includes(filter.value.trim().toUpperCase()),
  ),
);
const seller = (id: string) => "S" + Math.max(1, Number(id.slice(1)) - 1);
const day = (w: View) =>
  w.days[Math.min(Math.floor(w.seq / w.width), w.days.length - 1)];
function leave() {
  stream?.close();
  revision++;
  base = "";
  v.value = undefined;
  messages.value = [];
  draft.value =
    extra.value =
    notice.value =
    filter.value =
    query.value =
    special.value =
      "";
  result.value = sources.value = undefined;
  connected.value = false;
}
function reset() {
  leave();
  games.value = [];
  user.value = undefined;
  page.value = 0;
  signin.value = true;
}
async function api(
  path: string,
  data?: unknown,
  method = data === undefined ? "GET" : "POST",
) {
  const headers: Record<string, string> = {
    "X-CSRF-Token": user.value?.csrf ?? "",
  };
  if (method === "POST") {
    headers["Content-Type"] = "application/json";
    headers["Idempotency-Key"] = crypto.randomUUID();
  }
  const init = { headers, method, body: JSON.stringify(data) };
  let r: Response;
  try {
    r = await fetch("/api/v1" + path, init);
  } catch (e) {
    if (method !== "POST" || !user.value) throw e;
    r = await fetch("/api/v1" + path, init);
  }
  const body = await r.json();
  if (!r.ok) {
    if (r.status === 401 && user.value) reset();
    throw new Error(errors[body.detail] ?? "暂时无法完成，请刷新重试");
  }
  return body;
}
async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = e instanceof Error ? e.message : "网络异常";
  } finally {
    busy.value = false;
  }
}
async function lobby(p = 0) {
  leave();
  page.value = p;
  games.value = await api("/games?limit=10&offset=" + p * 10);
}
onMounted(async () => {
  try {
    user.value = await api("/sessions/current");
  } catch {
    return;
  }
  await run(() => lobby());
});
async function login() {
  user.value = await api(signin.value ? "/sessions" : "/invitations/redeem", {
    name: name.value,
    password: password.value,
    ...(signin.value ? {} : { invite: invite.value }),
  });
  password.value = invite.value = "";
  await lobby();
}
async function history() {
  const entry = rooms.value.find(([, label]) => label === room.value),
    r = revision;
  if (!entry) return;
  const items = [];
  let cursor = "";
  do {
    const p = await api(base + "/history?handle=" + entry[0] + cursor);
    if (r !== revision || room.value !== entry[1]) return;
    items.push(...p.items);
    cursor = p.next_cursor ? "&cursor=" + p.next_cursor : "";
  } while (cursor);
  messages.value = items;
  await nextTick();
  if (log.value) log.value.scrollTop = log.value.scrollHeight;
}
async function refresh() {
  if (!base) return;
  const r = ++revision,
    w: View = await api(base + "/view");
  if (r !== revision) return;
  v.value = w;
  result.value = sources.value = undefined;
  if (!rooms.value.some(([, l]) => l === room.value))
    room.value = rooms.value[0]?.[1] ?? "";
  if (tab.value === 1) await history();
}
watch(
  room,
  () => {
    draft.value = "";
  },
  { flush: "sync" },
);
watch([tab, room], () => {
  messages.value = [];
  if (tab.value === 1 && v.value)
    history().catch((e) => (error.value = e.message));
});
async function openGame(id: string) {
  leave();
  tab.value = 0;
  room.value = "私信 A";
  base = "/games/" + id;
  await refresh();
  if (!v.value) return;
  const es = new EventSource(
    "/api/v1" + base + "/events?after=" + v.value.after,
  );
  stream = es;
  es.onopen = () => (connected.value = true);
  es.onerror = () => {
    connected.value = false;
    if (es.readyState === 2)
      api("/sessions/current").catch((e) => (error.value = e.message));
  };
  es.addEventListener("revoked", () => {
    reset();
    error.value = errors.SESSION;
  });
  const update = () => {
    if (es === stream) refresh().catch((e) => (error.value = e.message));
  };
  es.addEventListener("progress", update);
  es.addEventListener("resync", update);
}
async function manage(op: string) {
  const w = v.value!;
  if (op === "archive" && !confirm("归档后只能查看，确认归档？")) return;
  try {
    await api(base + "/" + op, {
      expected_seq: w.seq,
      generation: w.generation,
    });
  } finally {
    await refresh();
  }
}
async function act(o?: Option, args?: Record<string, string>) {
  const w = v.value!;
  try {
    const r = await api(base + "/actions", {
      expected_seq: w.seq,
      request_id: w.request_id,
      view_token: w.view_token,
      ...(o ? { action_id: o.id, args } : {}),
    });
    notice.value =
      "上一行动 · " +
      ((
        { RECORDED: "已记录", WAIT: "等待", SENT: "已发送" } as Record<
          string,
          string
        >
      )[r.receipt.code] || r.receipt.code);
    if (o?.args_schema === "comm.text.v1") draft.value = "";
    special.value = extra.value = "";
  } finally {
    await refresh();
  }
}
function execute() {
  const o = other.value.find((o) => o.id === special.value);
  if (o)
    return act(
      o,
      o.args_schema === "comm.empty.v1"
        ? {}
        : {
            [o.args_schema === "comm.title.v1" ? "title" : "query"]:
              extra.value,
          },
    );
  return Promise.resolve();
}
async function search(cursor = "") {
  const r = revision,
    p = await api(
      base +
        "/information?q=" +
        encodeURIComponent(query.value) +
        "&cursor=" +
        encodeURIComponent(cursor),
    );
  if (revision === r) {
    result.value = p;
    sources.value = undefined;
  }
}
async function explain(handle: string) {
  const r = revision,
    p = await api(base + "/information?handle=" + encodeURIComponent(handle));
  if (r === revision) sources.value = p;
}
</script>
<template>
  <header>
    <div class="wrap">
      <b class="brand"><House />一套房</b><span class="caption">MOIRALOOM</span
      ><span class="grow"></span
      ><template v-if="user"
        ><small v-if="user.demo">本地演示</small><span>{{ user.name }}</span
        ><button
          title="退出登录"
          @click="
            run(async () => {
              await api('/sessions/current', undefined, 'DELETE');
              reset();
            })
          "
        >
          <LogOut /></button
      ></template>
    </div>
  </header>
  <p v-if="error" role="alert" @click="error = ''">{{ error }} ×</p>
  <main v-if="!user" class="entry wrap">
    <section class="poster">
      <City />
      <div>
        <small>MOIRALOOM &nbsp; / &nbsp; 城市模拟</small>
        <h1>一套房</h1>
        <p>六套房源，八位对手与伙伴。<br />作为中介，你有三十天促成交易。</p>
      </div>
    </section>
    <form class="login" @submit.prevent="run(login)">
      <h2>{{ signin ? "欢迎回来" : "加入内测" }}</h2>
      <p>
        {{ signin ? "登录后继续你的房产故事。" : "使用一次性邀请码创建账号。" }}
      </p>
      <label
        >账号<input
          v-model.trim="name"
          required
          pattern="[A-Za-z0-9_\-]{3,32}"
          autocomplete="username"
          placeholder="3–32 位字母、数字、_ 或 -"
      /></label>
      <label
        >密码<input
          v-model="password"
          required
          type="password"
          minlength="12"
          maxlength="128"
          :autocomplete="signin ? 'current-password' : 'new-password'"
          placeholder="至少 12 位"
      /></label>
      <label v-if="!signin"
        >邀请码<input
          v-model.trim="invite"
          required
          placeholder="输入内测邀请码"
      /></label>
      <button class="primary" :disabled="busy">
        {{ signin ? "登录" : "注册并登录" }}<ArrowRight />
      </button>
      <button
        type="button"
        @click="
          signin = !signin;
          error = '';
        "
      >
        {{ signin ? "使用邀请码注册" : "已有账号，返回登录" }}
      </button>
    </form>
  </main>
  <main class="wrap" v-else-if="!v">
    <section class="banner">
      <div>
        <small>中介 M1 &nbsp; / &nbsp; 房产模拟</small>
        <h1>我的游戏</h1>
        <button
          class="primary"
          :disabled="busy"
          @click="run(async () => openGame((await api('/games', {})).game))"
        >
          <Plus />新建游戏
        </button>
      </div>
      <City />
    </section>
    <h2>游戏存档</h2>
    <p v-if="!games.length">暂无存档。新建游戏，进入独立的房产市场。</p>
    <button
      v-for="w in games"
      :key="w.game"
      class="save"
      @click="run(() => openGame(w.game))"
    >
      <Building2 />一套房 · {{ w.game.slice(-6)
      }}<small>{{ new Date(w.created * 1000).toLocaleString() }}</small
      ><span class="grow"></span>{{ labels[w.state] }}<ArrowRight />
    </button>
    <button v-if="page" @click="run(() => lobby(page - 1))">上一页</button
    ><button v-if="games.length === 10" @click="run(() => lobby(page + 1))">
      下一页
    </button>
  </main>
  <main class="wrap game" v-else>
    <div class="tools">
      <button @click="run(() => lobby())"><ArrowLeft />存档</button
      ><small>中介 M1 · {{ v.game.slice(-6) }}</small
      ><span class="grow"></span
      ><small data-testid="connection"
        ><Radio />{{ connected ? "实时连接" : "连接中" }}</small
      >
      <button title="刷新" @click="run(() => openGame(v!.game))">
        <RefreshCw />
      </button>
      <button
        v-if="['READY', 'RUNNING'].includes(v.state)"
        :disabled="busy || !!v.pause"
        @click="run(() => manage('pause'))"
      >
        <Pause />{{ v.pause ? "暂停中" : "暂停" }}
      </button>
      <button v-if="v.state === 'PAUSED'" @click="run(() => manage('resume'))">
        <Play />继续游戏
      </button>
      <button
        v-if="!['RUNNING', 'ARCHIVED'].includes(v.state)"
        @click="run(() => manage('archive'))"
      >
        <Archive />归档
      </button>
    </div>
    <section class="timeline">
      <div>
        <small>市场日历</small>
        <h2>第 {{ day(v) }} 天 <small>/ 30 天</small></h2>
      </div>
      <div class="grow">
        <b data-testid="state"
          >{{ labels[v.state] }}
          {{
            v.state === "RUNNING"
              ? (v.seq % v.width) - 1 + " / " + (v.width - 1)
              : ""
          }}</b
        >
        <p>
          {{
            v.reason || notice || "每轮选择一次行动，随后由其他角色依次行动。"
          }}
        </p>
      </div>
      <button
        class="primary"
        :disabled="busy || !v.can_wait"
        @click="run(() => act())"
      >
        <Clock3 />等待一轮
      </button>
    </section>
    <nav>
      <button
        v-for="(item, i) in ['房源', '沟通', '调查', '交易']"
        :key="item"
        :class="{ active: tab === i }"
        @click="tab = i"
      >
        <component
          :is="[Building2, MessagesSquare, FolderSearch, NotebookText][i]"
        />{{ item
        }}<em v-if="i === 1 && v.incoming.length">{{ v.incoming.length }}</em>
      </button>
    </nav>
    <template v-if="tab === 0">
      <div class="row">
        <h2>房源市场</h2>
        <div class="grow"></div>
        <input
          class="filter"
          v-model="filter"
          placeholder="搜索小区、编号或装修"
        />
      </div>
      <p class="news" v-if="v.facts.news"><b>市场动态</b> {{ v.facts.news }}</p>
      <section class="grid">
        <article v-for="h in houses" :key="h.id">
          <City :n="Number(h.id.slice(1))" />
          <div class="card">
            <div class="row">
              <small>{{ h.id }}</small>
              <h3>{{ h.district }}</h3>
              <div class="grow"></div>
              <strong>{{ h.price / 10000 }} 万</strong>
            </div>
            <p>{{ h.area }} m²　{{ h.finish }}　房龄 {{ h.age }} 年</p>
            <p>
              通勤 {{ h.commute }} 分钟 · 最早第
              {{ h.earliest_delivery_day }} 天交付
            </p>
            <button
              @click="
                room = '私信 ' + seller(h.id);
                tab = 1;
              "
            >
              联系初始房主 {{ seller(h.id) }}<ArrowRight />
            </button>
          </div>
        </article>
      </section>
      <p v-if="!houses?.length">没有符合条件的房源。</p></template
    >

    <template v-if="tab === 1">
      <div class="chat">
        <aside>
          <button
            v-for="[id, label] in rooms"
            :key="id"
            :class="{ active: label === room }"
            @click="room = label"
          >
            {{ label }}<small v-if="v.incoming.includes(id)">新消息</small>
          </button>
        </aside>
        <section>
          <h3>{{ room }}</h3>
          <div class="log" ref="log">
            <p v-if="!messages.length">
              暂无消息。可以先询问需求或核实房源情况。
            </p>
            <div
              v-for="m in messages"
              :key="m.id"
              :class="{ mine: m.speaker === 'M1' }"
            >
              <small>{{ m.speaker }}</small>
              <p>{{ m.text }}</p>
            </div>
          </div>
          <form
            class="row"
            @submit.prevent="
              sendOption && draft && run(() => act(sendOption, { text: draft }))
            "
          >
            <input
              :key="room"
              v-model="draft"
              placeholder="输入消息，发送将消耗一次行动"
              maxlength="400"
              required
            /><button
              class="primary"
              :disabled="!draft.trim() || !sendOption || busy"
            >
              <Send />发送
            </button>
          </form>
        </section>
      </div>
      <form
        class="row extras"
        v-if="other.length"
        @submit.prevent="run(execute)"
      >
        <select v-model="special" aria-label="更多行动">
          <option value="">更多行动</option>
          <option v-for="o in other" :key="o.id" :value="o.id">
            {{ o.label }}
          </option></select
        ><input
          v-if="
            special &&
            other.find((o) => o.id === special)?.args_schema !== 'comm.empty.v1'
          "
          v-model.trim="extra"
          placeholder="输入群名或查询内容"
          required
        /><button :disabled="!special || busy">执行行动</button>
      </form>
    </template>
    <section v-if="tab === 2" class="panel">
      <h2>调查档案</h2>
      <p>仅检索你已获得的资料。角色的陈述需要交叉核验。</p>
      <form class="row" @submit.prevent="run(() => search())">
        <input
          v-model="query"
          placeholder="输入关键词，如漏水"
          maxlength="128"
        /><button class="primary"><Search />检索</button>
      </form>
      <template v-if="result"
        ><p v-if="!result.hits.length">没有可见的相关记录。</p>
        <button
          v-for="h in result.hits"
          :key="h.handle"
          @click="run(() => explain(h.handle))"
        >
          {{ h.subject }} · {{ h.text }} 查看来源</button
        ><button
          v-if="result.cursor"
          @click="run(() => search(result!.cursor))"
        >
          下一页
        </button>
        <pre v-if="sources">{{ sources }}</pre>
      </template>
    </section>
    <section class="panel" v-if="tab === 3">
      <h2>报价与协议</h2>
      <p>消息中的意向不等同于签约，以正式交易记录为准。</p>
      <h3>可见报价</h3>
      <p v-if="!v.facts.offers.length">暂无报价</p>
      <p v-for="o in v.facts.offers">
        {{ o.buyer }} · {{ o.home }} · {{ o.amount / 10000 }} 万元
      </p>
      <h3>可见协议</h3>
      <p v-if="!v.facts.agreements.length">暂无协议</p>
      <p v-for="a in v.facts.agreements">
        {{ a.home }} · {{ a.author }} · {{ a.state }} · 已签署
        {{ a.signed.join("、") || "无" }}
      </p>
    </section>
  </main>
</template>
