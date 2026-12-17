<script setup lang="ts">
import { onMounted, ref, watch } from 'vue'
import { channelApi } from '@/api/channels'
import type { MessageOut, ThreadOut } from '@/types/muse'

const props = defineProps<{ channelId: number | null }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()

const threads = ref<ThreadOut[]>([])
const active = ref<ThreadOut | null>(null)
const messages = ref<MessageOut[]>([])
const title = ref('')
const draft = ref('')
const loading = ref(false)

async function load() {
  if (!props.channelId) return
  loading.value = true
  try {
    threads.value = (await channelApi.listThreads(props.channelId)).items
  } catch {
    emit('toast', { text: '话题串加载失败', tone: 'error' })
  } finally {
    loading.value = false
  }
}

async function open(thread: ThreadOut) {
  if (!props.channelId) return
  active.value = thread
  messages.value = (await channelApi.listThreadMessages(props.channelId, thread.id)).items
}

async function create() {
  if (!props.channelId || !title.value.trim()) return
  const thread = await channelApi.createThread(props.channelId, { title: title.value.trim() })
  title.value = ''
  await load()
  await open(thread)
}

async function setStatus(thread: ThreadOut, status: string) {
  if (!props.channelId) return
  await channelApi.updateThread(props.channelId, thread.id, { status })
  await load()
  if (active.value?.id === thread.id) active.value = { ...thread, status: status as ThreadOut['status'] }
}

async function reply() {
  if (!props.channelId || !active.value || !draft.value.trim()) return
  await channelApi.postThreadMessage(props.channelId, active.value.id, draft.value.trim())
  draft.value = ''
  await open(active.value)
  await load()
}

watch(() => props.channelId, () => { active.value = null; messages.value = []; load() })
onMounted(load)
</script>

<template>
  <div class="flex-1 overflow-y-auto p-3 space-y-3 text-[13px]">
    <form class="flex gap-2" @submit.prevent="create">
      <input v-model="title" class="flex-1 min-w-0 rounded-lg border border-[#E4E4E8] bg-white px-2.5 py-2" placeholder="新建话题串标题" />
      <button class="rounded-lg bg-[#18181B] text-white px-3 py-2 shrink-0" type="submit">新建</button>
    </form>
    <p v-if="loading" class="text-[#8A8A93]">加载中…</p>
    <p v-else-if="!threads.length" class="text-[#8A8A93]">还没有话题串。具体问题开一个话题串，频道主线保持干净。</p>
    <div v-for="thread in threads" :key="thread.id" class="rounded-xl border border-[#E8E8EC] bg-white p-3">
      <button class="w-full text-left" @click="open(thread)">
        <div class="font-medium text-[#111113]">{{ thread.title || `话题 #${thread.id}` }}</div>
        <div class="mt-0.5 text-[11px] text-[#8A8A93]">
          {{ thread.status === 'open' ? '进行中' : thread.status === 'resolved' ? '已解决' : '已归档' }}
          · {{ thread.message_count }} 条回复
          <template v-if="thread.task_id"> · 任务 #{{ thread.task_id }}</template>
        </div>
      </button>
      <div class="mt-2 flex gap-2 text-[11px]">
        <button v-if="thread.status === 'open'" class="text-[#3370FF]" @click="setStatus(thread, 'resolved')">标记已解决</button>
        <button v-else class="text-[#3370FF]" @click="setStatus(thread, 'open')">重新打开</button>
        <button v-if="thread.status !== 'archived'" class="text-[#8A8A93]" @click="setStatus(thread, 'archived')">归档</button>
      </div>
      <div v-if="active?.id === thread.id" class="mt-3 space-y-2 border-t border-[#F0F0F3] pt-3">
        <div v-for="msg in messages" :key="msg.id" class="rounded-lg bg-[#F7F7F8] px-2.5 py-2">
          <div class="text-[11px] text-[#8A8A93]">{{ msg.sender_name }}</div>
          <div class="whitespace-pre-wrap break-words">{{ msg.content }}</div>
        </div>
        <form class="flex gap-2" @submit.prevent="reply">
          <input v-model="draft" class="flex-1 min-w-0 rounded-lg border border-[#E4E4E8] px-2.5 py-2" placeholder="在话题串里回复（可 @ 成员）" />
          <button class="rounded-lg bg-[#18181B] text-white px-3 py-2 shrink-0" type="submit">发送</button>
        </form>
      </div>
    </div>
  </div>
</template>
