<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'

const props = defineProps<{
  mood: 'idle' | 'typing' | 'listening' | 'thinking'
  compact?: boolean
}>()
const poses = ['idle', 'wave', 'listening', 'thinking'] as const
const waving = ref(false)
const reducedMotion = ref(false)
const pose = computed(() => {
  if (props.mood === 'typing' || props.mood === 'listening') return 'listening'
  if (props.mood === 'thinking') return 'thinking'
  return waving.value ? 'wave' : 'idle'
})

let greetingTimer: ReturnType<typeof setTimeout> | undefined
let finishTimer: ReturnType<typeof setTimeout> | undefined
let motionPreference: MediaQueryList | undefined

function canWave() {
  return props.mood === 'idle' && !reducedMotion.value
}

function scheduleGreeting(delay: number) {
  clearTimeout(greetingTimer)
  if (canWave()) greetingTimer = setTimeout(greet, delay)
}

function greet() {
  if (!canWave() || waving.value) return
  clearTimeout(greetingTimer)
  waving.value = true
  finishTimer = setTimeout(() => {
    waving.value = false
    scheduleGreeting(13500)
  }, 1450)
}

function resetGreeting(delay = 7200) {
  clearTimeout(greetingTimer)
  clearTimeout(finishTimer)
  waving.value = false
  scheduleGreeting(delay)
}

function syncMotionPreference() {
  reducedMotion.value = motionPreference?.matches ?? false
  resetGreeting()
}

watch(() => props.mood, () => resetGreeting())
onMounted(() => {
  motionPreference = window.matchMedia('(prefers-reduced-motion: reduce)')
  motionPreference.addEventListener('change', syncMotionPreference)
  reducedMotion.value = motionPreference.matches
  resetGreeting(props.compact ? 7200 : 1100)
})
onBeforeUnmount(() => {
  clearTimeout(greetingTimer)
  clearTimeout(finishTimer)
  motionPreference?.removeEventListener('change', syncMotionPreference)
})
</script>

<template>
  <span
    class="chat-character"
    :class="{ 'chat-character--compact': compact }"
    :data-mood="mood"
    :data-pose="pose"
    aria-hidden="true"
    @pointerenter="$event.pointerType === 'mouse' && greet()"
  >
    <span class="chat-character__stage">
      <span class="chat-character__motion">
        <img
          v-for="name in poses"
          :key="name"
          class="chat-character__sprite"
          :class="{ 'chat-character__sprite--visible': pose === name }"
          :src="`/images/assistant/xiaobianliang-${name}.webp`"
          width="256"
          height="416"
          alt=""
          draggable="false"
          decoding="async"
        />
      </span>
    </span>
  </span>
</template>

<style scoped>
.chat-character {
  position: relative;
  isolation: isolate;
  display: inline-block;
  flex: none;
  height: var(--chat-character-height, 168px);
  aspect-ratio: 256 / 416;
  vertical-align: middle;
}

.chat-character__stage,
.chat-character__motion,
.chat-character__sprite {
  position: absolute;
  inset: 0;
}

.chat-character__stage {
  transform-origin: 45% 94%;
  transition: transform .38s ease-out;
}

.chat-character__motion {
  transform-origin: 45% 94%;
  animation: chat-character-breathe 5.2s ease-in-out infinite;
}

.chat-character__sprite {
  width: 100%;
  height: 100%;
  opacity: 0;
  object-fit: contain;
  pointer-events: none;
  transition: opacity .18s ease-in-out;
}

.chat-character__sprite--visible {
  opacity: 1;
}

.chat-character[data-mood="typing"] .chat-character__stage {
  transform: translateX(2%) rotate(3deg) scale(1.025);
}

.chat-character[data-mood="listening"] .chat-character__stage {
  transform: rotate(-2deg);
}

.chat-character[data-mood="thinking"] .chat-character__stage {
  transform: rotate(1.4deg) scale(.985);
}

.chat-character[data-pose="wave"] .chat-character__motion {
  animation: chat-character-greet 1.2s ease-in-out both;
}

.chat-character--compact {
  width: 42px;
  height: 50px;
  overflow: hidden;
  border-radius: 14px;
}

.chat-character--compact .chat-character__stage {
  inset: 1px auto auto -38%;
  width: 176%;
  aspect-ratio: 256 / 416;
  transform-origin: 50% 23%;
}

.chat-character--compact .chat-character__motion {
  transform-origin: 50% 22%;
}

@keyframes chat-character-breathe {
  0%, 100% { transform: rotate(-.35deg) scaleY(1); }
  50% { transform: rotate(.65deg) scaleY(1.014); }
}

@keyframes chat-character-greet {
  0%, 100% { transform: rotate(0); }
  23%, 62% { transform: rotate(-3.6deg) scale(1.015); }
  43%, 80% { transform: rotate(-.6deg); }
}

@media (prefers-reduced-motion: reduce) {
  .chat-character__stage,
  .chat-character__motion,
  .chat-character__sprite {
    animation: none !important;
    transform: none !important;
    transition: none;
  }
}
</style>
