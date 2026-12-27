<script setup lang="ts">
const { n = 0 } = defineProps<{ n?: number }>();
const sky = [
  "#e7caa2",
  "#b5d6d1",
  "#eed2b8",
  "#a6c7d5",
  "#f1d6a0",
  "#c4d5bf",
  "#c5cadf",
];
</script>
<template>
  <svg
    class="city"
    viewBox="0 0 540 320"
    preserveAspectRatio="xMidYMid slice"
    aria-hidden="true"
  >
    <rect width="540" height="320" :fill="sky[n]" />
    <circle :cx="n % 2 ? 140 : 390" cy="92" r="59" fill="#fff2c9" />
    <path
      d="M0 180 Q83 69 213 195 T540 115 V320H0"
      fill="#829990"
      opacity=".55"
    />
    <path
      d="M0 150 L90 175 210 140 390 201 540 106V320H0"
      fill="#446e66"
      opacity=".42"
    />
    <g fill="#fdf2d6" opacity=".85">
      <path d="M12 79q12-10 32-9q26-37 54-5q17-7 40 14Z" />
      <path d="M315 124q21-18 38-12q24-27 53-1q25-6 53 13Z" />
    </g>
    <g stroke="#36534b" fill="none" stroke-width="2">
      <path
        v-for="i in 3"
        :key="i"
        :transform="
          'translate(' + (245 + i * 21) + ' ' + (48 - (i % 2) * 15) + ')'
        "
        d="M0 0q5 0 9 5q3-6 9-6"
      />
    </g>
    <g v-for="i in 17" :key="i" fill="#648780">
      <rect
        :x="i * 33 - 36"
        :y="185 - ((i * 37) % 51)"
        width="27"
        height="120"
      />
    </g>
    <g
      v-for="(x, i) in [47, 364, 203]"
      :key="x"
      :transform="
        'translate(' +
        x +
        ' ' +
        (i == 2
          ? 65 + (n % 3) * 24
          : i == 1
            ? 118 - n * 5
            : 139 + (n % 2) * 24) +
        ')'
      "
    >
      <path d="M0 13L40 0H155L113 13Z" fill="#f9eacf" />
      <rect
        y="13"
        width="113"
        height="250"
        :fill="i == 2 ? '#f4e1bd' : i ? '#e79766' : '#edd2af'"
      />
      <path d="M113 13L155 0V260H113" :fill="i == 2 ? '#ac654c' : '#835649'" />
      <path
        d="M-4 16H113L158 2"
        stroke="#294c46"
        stroke-width="7"
        fill="none"
      />
      <path
        d="M34 0V-14H67V0M47-14V-32M36-28H58"
        stroke="#37574f"
        stroke-width="3"
        fill="#37574f"
      />
      <g v-for="j in 7" :key="j" :transform="'translate(0 ' + j * 30 + ')'">
        <g v-for="k in 4" :key="k">
          <rect
            :x="k * 26 - 16"
            width="15"
            height="19"
            :fill="(j + k + i + n) % 6 ? '#365b56' : '#ffbb65'"
          />
          <path :d="'M' + (k * 26 - 9) + ' 0v19'" stroke="#e4d4b7" />
        </g>
        <path d="M122 0l10-3v19l-10 3ZM138-5l10-3v19l-10 3Z" fill="#473f38" />
        <path
          v-if="i == 2 || n % 2"
          d="M3 13h54v9H3zM3 10h54"
          stroke="#3a5951"
          fill="#bc6544"
        />
        <path d="M0 23H113" stroke="#7b5746" opacity=".6" />
      </g>
    </g>
    <path d="M0 260Q90 226 202 277T540 241V320H0" fill="#305c50" />
    <g
      v-for="(x, i) in [8, 59, 105, 175, 367, 457, 524]"
      :key="x"
      :transform="'translate(' + x + ' ' + (196 + ((i * 23) % 70)) + ')'"
    >
      <ellipse
        rx="37"
        ry="61"
        :fill="['#244c41', '#8f9c59', '#bb673d', '#577962'][i % 4]"
      />
      <path
        d="M0 -33V130M0 16l-21-22M0-6l17-15"
        stroke="#1e443d"
        stroke-width="4"
        fill="none"
      />
    </g>
    <path d="M0 309Q71 280 218 305T540 283V320H0" fill="#183e37" />
  </svg>
</template>
