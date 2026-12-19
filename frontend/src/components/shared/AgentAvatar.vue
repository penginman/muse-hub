<template>
  <span class="inline-flex shrink-0 items-center justify-center overflow-hidden" :class="toneClass">
    <img
      v-if="hubPreviewUrl"
      :src="hubPreviewUrl"
      data-testid="agent-custom-avatar-image"
      class="h-full w-full object-cover"
      alt=""
      aria-hidden="true"
    />
    <video
      v-else-if="videoUrl"
      ref="videoEl"
      :src="videoUrl"
      :poster="previewUrl || undefined"
      :style="previewStyle"
      data-testid="agent-avatar-video"
      class="h-full w-full object-cover"
      autoplay
      loop
      muted
      playsinline
      aria-hidden="true"
    ></video>
    <img
      v-else-if="previewUrl"
      :src="previewUrl"
      data-testid="agent-avatar-image"
      class="h-full w-full object-cover"
      alt=""
      aria-hidden="true"
    />
    <span v-else aria-hidden="true">{{ initials }}</span>
  </span>
</template>

<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from 'vue'
import type { AvatarState } from '@/api/voiceAvatarDiag'
import { loadAgentAvatar, loadAvatarThumbnail, loadAvatarVideo, loadHubAvatarUrl } from '@/composables/useAgentAvatars'
import { avatarMotionEnabled } from '@/composables/useAvatarMotion'
import type { AgentStatus } from '@/types/agents'
import { avatarSceneAssetId, resolveAvatarScene } from '@/utils/avatarScene'

const props = withDefaults(defineProps<{
  agentId: number
  name?: string
  toneClass?: string
  agentStatus?: AgentStatus | null
  agentStep?: string | null
  agentProgress?: number | null
  customAvatarUrl?: string | null
  enableNative?: boolean
}>(), {
  name: '',
  toneClass: '',
  agentStatus: null,
  agentStep: null,
  agentProgress: null,
  customAvatarUrl: null,
  enableNative: true,
})

const avatar = ref<AvatarState | null>(null)
const hubPreviewUrl = ref('')
let hubSeq = 0
const videoEl = ref<HTMLVideoElement | null>(null)
let videoObserver: IntersectionObserver | null = null
const previewUrl = ref('')
const videoUrl = ref('')
let requestSeq = 0
let mediaSeq = 0
let previewKey = ''

const initials = computed(() => (props.name || '?').trim().slice(0, 2).toUpperCase())
const previewAsset = computed(
  () =>
    avatar.value?.assets.find((a) => (a.id === 'portrait.base' || a.id === 'status.idle') && a.preview_path) ??
    avatar.value?.assets.find((a) => a.preview_path),
)
const scene = computed(() => resolveAvatarScene(props.agentStatus, props.agentStep, props.agentProgress))
const previewStyle = computed(() =>
  previewUrl.value
    ? { backgroundImage: `url(${previewUrl.value})`, backgroundSize: 'cover', backgroundPosition: 'center' }
    : undefined,
)
const videoAsset = computed(
  () =>
    avatar.value?.assets.find((a) => a.id === avatarSceneAssetId(scene.value) && a.video_path) ??
    avatar.value?.assets.find((a) => a.id === 'status.idle' && a.video_path) ??
    avatar.value?.assets.find((a) => a.video_path),
)

function releaseMedia(): void {
  if (previewUrl.value) URL.revokeObjectURL(previewUrl.value)
  if (videoUrl.value) URL.revokeObjectURL(videoUrl.value)
  previewUrl.value = ''
  videoUrl.value = ''
}

async function refreshMedia(): Promise<void> {
  if (!props.enableNative) return
  const seq = ++mediaSeq
  const p = previewAsset.value
  const v = videoAsset.value
  let nextPreview = ''
  if (p?.preview_path) {
    if (p.preview_path === previewKey && previewUrl.value) {
      nextPreview = previewUrl.value
    } else {
      try {
        const blob = await loadAvatarThumbnail(props.agentId, p.preview_path)
        if (seq !== mediaSeq) return
        nextPreview = URL.createObjectURL(blob)
        previewKey = p.preview_path
      } catch { /* fall back to initials */ }
    }
  }
  if (seq !== mediaSeq) return
  if (nextPreview && nextPreview !== previewUrl.value) {
    const previousPreview = previewUrl.value
    previewUrl.value = nextPreview
    if (previousPreview) URL.revokeObjectURL(previousPreview)
  }
  if (!avatarMotionEnabled.value || !v?.video_path) {
    if (videoUrl.value) URL.revokeObjectURL(videoUrl.value)
    videoUrl.value = ''
    return
  }
  try {
    const blob = await loadAvatarVideo(props.agentId, v.video_path)
    if (seq !== mediaSeq) return
    const nextVideo = URL.createObjectURL(blob)
    const previousVideo = videoUrl.value
    videoUrl.value = nextVideo
    if (previousVideo) URL.revokeObjectURL(previousVideo)
  } catch { /* keep the still preview */ }
}

async function load(): Promise<void> {
  const seq = ++requestSeq
  avatar.value = null
  mediaSeq += 1
  previewKey = ''
  releaseMedia()
  if (!props.enableNative) return
  const next = await loadAgentAvatar(props.agentId)
  if (seq !== requestSeq || !next) return
  avatar.value = next
  await refreshMedia()
}

async function loadHubAvatar(): Promise<void> {
  const seq = ++hubSeq
  hubPreviewUrl.value = ''
  if (!props.customAvatarUrl) return
  try {
    const url = await loadHubAvatarUrl(props.agentId, props.customAvatarUrl)
    if (seq === hubSeq) hubPreviewUrl.value = url
  } catch { /* fall back to native avatar */ }
}

watch([() => props.agentId, () => props.enableNative], load, { immediate: true })
watch(() => [props.agentId, props.customAvatarUrl] as const, loadHubAvatar, { immediate: true })
watch(avatarMotionEnabled, refreshMedia)
watch(scene, () => { if (avatar.value) void refreshMedia() })
onMounted(() => {
  // Many animated avatars decoding off-screen is a steady CPU/battery cost.
  if (typeof IntersectionObserver === 'undefined') return
  videoObserver = new IntersectionObserver((entries) => {
    for (const entry of entries) {
      const video = entry.target as HTMLVideoElement
      if (entry.isIntersecting) void video.play().catch(() => {})
      else video.pause()
    }
  })
  watch(videoEl, (el, previous) => {
    if (previous) videoObserver?.unobserve(previous)
    if (el) videoObserver?.observe(el)
  }, { immediate: true })
})
onBeforeUnmount(() => {
  videoObserver?.disconnect()
  requestSeq += 1
  mediaSeq += 1
  releaseMedia()
})
</script>
