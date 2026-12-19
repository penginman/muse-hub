<script setup lang="ts">
import { computed, onBeforeUnmount, ref, watch } from 'vue'
import { Archive, ChevronDown, ChevronRight, Plus, RefreshCw } from 'lucide-vue-next'
import { taskTicketApi } from '@/api/taskTickets'
import { t as i18nText } from '@/i18n'
import {
  archivedTickets,
  groupTickets,
  normalizeTicket,
  normalizeTicketList,
  ticketsFromLegacyTasks,
  type TaskTicket,
  type TicketStatus,
} from '@/utils/taskTickets'
import { formatChatTime } from '@/utils/chatTime'
import type { AgentOut, TaskOut } from '@/types/muse'

const props = defineProps<{
  channelId?: number | null
  agents: AgentOut[]
  legacyTasks?: TaskOut[]
  refreshKey?: number
}>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'jumpMessage', msgId: number): void
}>()

const tickets = ref<TaskTicket[]>([])
const loading = ref(false)
const loadError = ref('')
const expandedId = ref<number | null>(null)
const showArchived = ref(false)
const showCreate = ref(false)
const creating = ref(false)
const pendingAction = ref('')
const reviewNotes = ref<Record<number, string>>({})
const draft = ref({ title: '', assigneeId: '', detail: '' })
let loadSeq = 0

const groups = computed(() => groupTickets(tickets.value))
const archived = computed(() => archivedTickets(tickets.value))
const openCount = computed(() => tickets.value.length - archived.value.length)

const STATUS_LABELS: Record<TicketStatus, string> = {
  in_progress: 'tasks.0413',
  in_review: 'tasks.0414',
  todo: 'tasks.0415',
  rejected: 'tasks.0416',
  done: 'tasks.0417',
  cancelled: 'tasks.0418',
}
function statusLabel(status: TicketStatus): string {
  return i18nText(STATUS_LABELS[status])
}
function statusClass(status: TicketStatus): string {
  if (status === 'in_progress') return 'bg-[#18181B] text-white'
  if (status === 'in_review') return 'bg-[#FEF3C7] text-[#92400E] dark:bg-[#92400E]/25 dark:text-[#FCD34D]'
  if (status === 'rejected') return 'bg-[#FEE2E2] text-[#991B1B] dark:bg-[#991B1B]/25 dark:text-[#FCA5A5]'
  return 'bg-[#F4F4F5] text-[#52525B]'
}
function assigneeLabel(ticket: TaskTicket): string {
  const agent = ticket.assigneeAgentId
    ? props.agents.find((item) => item.id === ticket.assigneeAgentId)
    : props.agents.find((item) => item.handle === ticket.assigneeHandle)
  if (agent) return agent.display_name || `@${agent.handle}`
  if (ticket.assigneeHandle) return `@${ticket.assigneeHandle}`
  return i18nText('tasks.0429')
}

async function load(): Promise<void> {
  if (!props.channelId) {
    tickets.value = []
    return
  }
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const payload = await taskTicketApi.list(props.channelId)
    if (seq !== loadSeq) return
    tickets.value = normalizeTicketList(payload)
  } catch (error) {
    if (seq !== loadSeq) return
    // Ticket API not deployed yet: fall back to the legacy task list view.
    const fallback = ticketsFromLegacyTasks(props.legacyTasks ?? [])
    tickets.value = fallback
    if (!fallback.length) {
      loadError.value = error instanceof Error ? error.message : i18nText('tasks.0425')
    }
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}

watch(() => props.channelId, () => { expandedId.value = null; void load() }, { immediate: true })

// ticket.updated broadcasts bump refreshKey (via the workspace store);
// coalesce bursts so a batch of updates triggers one reload, not many.
let refreshTimer: number | null = null
watch(() => props.refreshKey, (value, previous) => {
  if (value === undefined || value === previous) return
  if (refreshTimer !== null) window.clearTimeout(refreshTimer)
  refreshTimer = window.setTimeout(() => {
    refreshTimer = null
    void load()
  }, 300)
})
onBeforeUnmount(() => {
  if (refreshTimer !== null) window.clearTimeout(refreshTimer)
})

async function toggle(ticket: TaskTicket): Promise<void> {
  if (expandedId.value === ticket.id) {
    expandedId.value = null
    return
  }
  expandedId.value = ticket.id
  if (!props.channelId) return
  try {
    const detail = normalizeTicket((await taskTicketApi.detail(props.channelId, ticket.id)) as Record<string, unknown>)
    if (detail.id === ticket.id) {
      tickets.value = tickets.value.map((item) => (item.id === ticket.id ? { ...item, ...detail } : item))
    }
  } catch {
    // List data already carries the fields we render; detail is best-effort.
  }
}

async function create(): Promise<void> {
  if (!props.channelId || creating.value) return
  const title = draft.value.title.trim()
  const assigneeId = Number(draft.value.assigneeId) || null
  if (!title || !assigneeId) {
    emit('toast', { text: i18nText('tasks.0427'), tone: 'error' })
    return
  }
  creating.value = true
  try {
    await taskTicketApi.create(props.channelId, {
      title,
      assignee_agent_id: assigneeId,
      detail: draft.value.detail.trim(),
    })
    draft.value = { title: '', assigneeId: '', detail: '' }
    showCreate.value = false
    emit('toast', { text: i18nText('tasks.0428'), tone: 'success' })
    await load()
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText('tasks.0425'), tone: 'error' })
  } finally {
    creating.value = false
  }
}

async function act(ticket: TaskTicket, action: 'cancel' | 'approve' | 'reject'): Promise<void> {
  if (!props.channelId || pendingAction.value) return
  pendingAction.value = `${action}-${ticket.id}`
  try {
    const note = (reviewNotes.value[ticket.id] ?? '').trim()
    if (action === 'cancel') await taskTicketApi.cancel(props.channelId, ticket.id, note)
    else if (action === 'approve') await taskTicketApi.close(props.channelId, ticket.id, note)
    else await taskTicketApi.reject(props.channelId, ticket.id, note)
    await load()
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText('tasks.0425'), tone: 'error' })
  } finally {
    pendingAction.value = ''
  }
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <div class="flex items-center justify-between gap-2">
      <span class="text-[12.5px] font-semibold text-[#111113]">{{ $t('tasks.0405') }} ({{ openCount }})</span>
      <span class="flex items-center gap-1">
        <button type="button" class="h-8 w-8 rounded-lg text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] dark:hover:bg-white/10 flex items-center justify-center pressable" :title="$t('tasks.0432')" :aria-label="$t('tasks.0432')" :disabled="loading" @click="load">
          <RefreshCw class="w-3.5 h-3.5" :class="{ 'animate-spin': loading }" />
        </button>
        <button type="button" class="h-10 sm:h-8 px-2.5 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white text-[11px] font-medium pressable inline-flex items-center gap-1" @click="showCreate = !showCreate">
          <Plus class="w-3.5 h-3.5" />{{ $t('tasks.0406') }}
        </button>
      </span>
    </div>

    <form v-if="showCreate" class="rounded-2xl border border-[#EAEAEF] bg-white p-3 space-y-2" @submit.prevent="create">
      <label class="block space-y-1">
        <span class="text-[11px] text-[#8A8A93]">{{ $t('tasks.0407') }}</span>
        <input v-model="draft.title" class="w-full h-9 rounded-lg border border-[#EAEAEF] bg-white px-2 text-[13px] text-[#111113] outline-none focus:border-[#C7C7D1]" />
      </label>
      <label class="block space-y-1">
        <span class="text-[11px] text-[#8A8A93]">{{ $t('tasks.0408') }}</span>
        <select v-model="draft.assigneeId" class="w-full h-9 rounded-lg border border-[#EAEAEF] bg-white px-2 text-[13px] text-[#111113] outline-none">
          <option value="" disabled>{{ $t('tasks.0408') }}</option>
          <option v-for="agent in agents" :key="agent.id" :value="agent.id">{{ agent.display_name }} (@{{ agent.handle }})</option>
        </select>
      </label>
      <label class="block space-y-1">
        <span class="text-[11px] text-[#8A8A93]">{{ $t('tasks.0409') }}</span>
        <textarea v-model="draft.detail" rows="3" class="w-full rounded-lg border border-[#EAEAEF] bg-white px-2 py-1.5 text-[13px] text-[#111113] outline-none focus:border-[#C7C7D1]" />
      </label>
      <button type="submit" :disabled="creating" class="h-9 w-full rounded-xl bg-[#18181B] text-white text-[12px] font-medium pressable disabled:opacity-50">{{ $t('tasks.0410') }}</button>
    </form>

    <div v-if="loadError" class="rounded-2xl border border-[#FECACA] bg-[#FEF2F2] dark:border-[#991B1B]/40 dark:bg-[#991B1B]/15 p-3 space-y-2">
      <p class="text-[11.5px] text-[#991B1B] dark:text-[#FCA5A5]">{{ $t('tasks.0425') }}：{{ loadError }}</p>
      <button type="button" class="h-8 px-2.5 rounded-lg border border-[#EAEAEF] bg-white text-[#52525B] pressable" @click="load">{{ $t('tasks.0426') }}</button>
    </div>

    <div v-else-if="!loading && tickets.length === 0" class="py-10 text-center text-[11.5px] text-[#8A8A93]">{{ $t('tasks.0411') }}</div>

    <section v-for="group in groups" :key="group.status" class="space-y-1.5">
      <h3 class="px-0.5 text-[11px] font-semibold text-[#8A8A93]">{{ statusLabel(group.status) }} ({{ group.items.length }})</h3>
      <article
        v-for="ticket in group.items"
        :key="ticket.id"
        class="rounded-2xl border border-[#EAEAEF] bg-white transition-[border-color] hover:border-[#C7C7D1]"
      >
        <button type="button" class="w-full p-3 text-left space-y-1.5" :aria-expanded="expandedId === ticket.id" @click="toggle(ticket)">
          <span class="flex items-center justify-between gap-2">
            <span class="min-w-0 truncate text-[13px] font-medium text-[#111113]">#{{ ticket.id }} {{ ticket.title }}</span>
            <span class="shrink-0 rounded-md px-1.5 py-0.5 text-[10.5px] font-medium" :class="statusClass(ticket.status)">{{ statusLabel(ticket.status) }}</span>
          </span>
          <span class="flex items-center justify-between gap-2 text-[11px] text-[#8A8A93]">
            <span class="truncate">{{ assigneeLabel(ticket) }}</span>
            <span class="shrink-0 tabular-nums">{{ $t('tasks.0430') }} {{ formatChatTime(ticket.updatedAt) }}</span>
          </span>
        </button>

        <div v-if="expandedId === ticket.id" class="border-t border-[#EAEAEF] p-3 pt-2 space-y-2.5">
          <div v-if="ticket.detail">
            <p class="text-[10.5px] font-semibold text-[#8A8A93]">{{ $t('tasks.0409') }}</p>
            <p class="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-[#111113]">{{ ticket.detail }}</p>
          </div>
          <div v-if="ticket.result">
            <p class="text-[10.5px] font-semibold text-[#8A8A93]">{{ $t('tasks.0419') }}</p>
            <p class="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-[#111113]">{{ ticket.result }}</p>
          </div>
          <div v-if="ticket.reviewNote">
            <p class="text-[10.5px] font-semibold text-[#8A8A93]">{{ $t('tasks.0420') }}</p>
            <p class="whitespace-pre-wrap break-words text-[12px] leading-relaxed text-[#52525B]">{{ ticket.reviewNote }}</p>
          </div>
          <button
            v-if="ticket.sourceMessageId"
            type="button"
            class="text-[11.5px] font-medium text-[#2563EB] hover:underline pressable"
            @click="emit('jumpMessage', ticket.sourceMessageId)"
          >{{ $t('tasks.0421') }} #{{ ticket.sourceMessageId }}</button>

          <div v-if="ticket.status === 'in_review'" class="space-y-1.5">
            <input
              v-model="reviewNotes[ticket.id]"
              class="w-full h-9 rounded-lg border border-[#EAEAEF] bg-white px-2 text-[12.5px] text-[#111113] outline-none focus:border-[#C7C7D1]"
              :placeholder="$t('tasks.0431')"
            />
            <div class="flex gap-1.5">
              <button type="button" :disabled="Boolean(pendingAction)" class="h-9 flex-1 rounded-xl bg-[#18181B] text-white text-[12px] font-medium pressable disabled:opacity-50" @click="act(ticket, 'approve')">{{ $t('tasks.0422') }}</button>
              <button type="button" :disabled="Boolean(pendingAction)" class="h-9 flex-1 rounded-xl border border-[#EAEAEF] bg-white text-[#52525B] text-[12px] font-medium pressable disabled:opacity-50" @click="act(ticket, 'reject')">{{ $t('tasks.0423') }}</button>
            </div>
          </div>
          <button
            type="button"
            :disabled="Boolean(pendingAction)"
            class="h-8 px-2.5 rounded-lg border border-[#EAEAEF] bg-white text-[11.5px] text-[#8A8A93] hover:text-[#991B1B] pressable disabled:opacity-50"
            @click="act(ticket, 'cancel')"
          >{{ $t('tasks.0424') }}</button>
        </div>
      </article>
    </section>

    <div v-if="archived.length" class="rounded-2xl border border-[#EAEAEF] bg-white overflow-hidden">
      <button type="button" class="w-full min-h-[40px] px-3 py-2 flex items-center justify-between text-[11.5px] text-[#52525B] hover:text-[#111113]" :aria-expanded="showArchived" @click="showArchived = !showArchived">
        <span class="flex items-center gap-1.5">
          <ChevronDown v-if="showArchived" class="w-3.5 h-3.5" /><ChevronRight v-else class="w-3.5 h-3.5" />
          <Archive class="w-3.5 h-3.5" />{{ $t('tasks.0412') }} ({{ archived.length }})
        </span>
      </button>
      <div v-if="showArchived" class="border-t border-[#EAEAEF] p-2 space-y-1.5">
        <article v-for="ticket in archived" :key="ticket.id" class="rounded-xl border border-[#EAEAEF] bg-white opacity-85">
          <button type="button" class="w-full p-2.5 text-left space-y-1" :aria-expanded="expandedId === ticket.id" @click="toggle(ticket)">
            <span class="flex items-center justify-between gap-2">
              <span class="min-w-0 truncate text-[12.5px] font-medium text-[#52525B]">#{{ ticket.id }} {{ ticket.title }}</span>
              <span class="shrink-0 rounded-md px-1.5 py-0.5 text-[10.5px] font-medium" :class="statusClass(ticket.status)">{{ statusLabel(ticket.status) }}</span>
            </span>
            <span class="flex items-center justify-between gap-2 text-[11px] text-[#8A8A93]">
              <span class="truncate">{{ assigneeLabel(ticket) }}</span>
              <span class="shrink-0 tabular-nums">{{ formatChatTime(ticket.updatedAt) }}</span>
            </span>
          </button>
          <div v-if="expandedId === ticket.id" class="border-t border-[#EAEAEF] p-2.5 space-y-2">
            <p v-if="ticket.detail" class="whitespace-pre-wrap break-words text-[12px] text-[#52525B]">{{ ticket.detail }}</p>
            <p v-if="ticket.result" class="whitespace-pre-wrap break-words text-[12px] text-[#111113]">{{ $t('tasks.0419') }}：{{ ticket.result }}</p>
            <p v-if="ticket.reviewNote" class="whitespace-pre-wrap break-words text-[12px] text-[#52525B]">{{ $t('tasks.0420') }}：{{ ticket.reviewNote }}</p>
            <button
              v-if="ticket.sourceMessageId"
              type="button"
              class="text-[11.5px] font-medium text-[#2563EB] hover:underline pressable"
              @click="emit('jumpMessage', ticket.sourceMessageId)"
            >{{ $t('tasks.0421') }} #{{ ticket.sourceMessageId }}</button>
          </div>
        </article>
      </div>
    </div>
  </div>
</template>
