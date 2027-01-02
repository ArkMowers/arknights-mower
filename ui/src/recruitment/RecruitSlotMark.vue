<script setup>
defineProps({ number: { type: Number, required: true }, done: Boolean })
const digitShapes = [
  'M10 19 39 0H62V120H31V34L10 46Z',
  'M3 39V31C3 10 13 0 38 0C62 0 73 9 73 31V36C73 53 62 63 46 76L25 94H72V120H1V93C1 77 13 67 27 55C42 42 44 39 44 32V29Q44 21 37 21Q30 21 30 30V39Z',
  'M3 38V29Q3 0 38 0Q72 0 72 28V34Q72 51 55 57Q73 60 73 80V90Q73 121 37 121Q0 121 1 89V81H30V91Q30 100 37 100Q44 100 44 91V79Q44 68 33 68H25V48H33Q43 48 43 37V29Q43 21 37 21Q30 21 30 30V38Z',
  'M37 0H71V71H78V94H71V120H43V94H0V72ZM43 71V33L23 71Z'
]
</script>
<template>
  <svg class="slot-number" viewBox="0 0 97 122" aria-hidden="true">
    <path fill-rule="evenodd" transform="translate(21 1) skewX(-10)" :d="digitShapes[number - 1]" />
  </svg>
  <Transition name="stamp">
    <svg v-if="done" class="slot-seal" viewBox="0 0 138 114" aria-hidden="true">
      <g transform="translate(9 0) skewX(-8)">
        <path
          d="M78 24A44 44 0 1 0 98 61"
          fill="none"
          stroke="currentColor"
          stroke-width="12"
          opacity=".78"
        />
        <path class="tick" d="M23 56 39 47 55 68 120 1 135 11 52 95Z" />
      </g>
    </svg>
  </Transition>
</template>
<style scoped>
.slot-number,
.slot-seal {
  position: absolute;
  left: 0;
  top: -4px;
  height: var(--num-size, 102px);
  width: auto;
  max-width: 46%;
  pointer-events: none;
  fill: currentColor;
  color: var(--number-color, var(--rc-muted));
  opacity: 0.11;
  transform-origin: top left;
  transition:
    height 0.45s var(--rc-ease),
    transform 0.45s var(--rc-ease),
    color 0.25s;
}
.slot-number {
  transform: scaleX(1.1);
}
.live-slot:first-child .slot-number {
  left: -2%;
}
.is-editing .slot-number {
  transform: translate(-5px, -2px) scaleX(1.08);
}
.slot-seal {
  left: calc(var(--num-size, 102px) * 0.93);
  top: 1px;
  opacity: 0.17;
  transition:
    opacity 0.3s,
    transform 0.4s var(--rc-ease);
}
.peek .slot-seal {
  transform: scale(1.012) rotate(-0.8deg);
  opacity: 0.21;
}
.tick {
  clip-path: inset(0);
  transition: clip-path 340ms var(--rc-ease) 54ms;
}
.stamp-enter-from .tick {
  clip-path: inset(0 100% 0 0);
}
.stamp-enter-from,
.stamp-leave-to {
  opacity: 0;
  transform: scale(0.9);
}
</style>
