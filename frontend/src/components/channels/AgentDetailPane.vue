<script setup lang="ts">
import { computed, ref } from 'vue'
import { ArrowLeft, ImageUp, RotateCcw } from 'lucide-vue-next'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import { resetHubAvatar, uploadHubAvatar } from '@/api/agentAvatar'
import { t as i18nText } from '@/i18n'
import NativeActivityGoalsPane from '@/components/tasks/NativeActivityGoalsPane.vue'
import NativeSchedulesSection from '@/components/tasks/NativeSchedulesSection.vue'
import AgentApiAccessPanel from '@/components/channels/AgentApiAccessPanel.vue'
import { agentStatusMeta } from '@/utils/chatComposer'
import type { AgentOut, MuseNativeTaskOut } from '@/types/muse'

const props = defineProps<{
  agent: AgentOut
  agents: AgentOut[]
  channelId: number | null
  channelRole?: string
  museNativeTasks: MuseNativeTaskOut[]
  museNativeLoading: boolean
}>()

const emit = defineEmits<{
  (e: 'back'): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'refreshMuseTasks'): void
  (e: 'controlMuseTask', payload: { agentId: number; jobId: string; action: 'pause' | 'resume' | 'run' | 'delete' }): void
  (e: 'clearExpiredMuseTasks', items: Array<{ agentId: number; jobId: string }>): void
}>()

const isNativeAgent = computed(() => props.agent.transport === 'muse_direct' && props.agent.has_muse_cookie)
const avatarBusy = ref(false)
const avatarInput = ref<HTMLInputElement | null>(null)

async function onAvatarFile(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!file || avatarBusy.value) return
  avatarBusy.value = true
  try {
    const url = await uploadHubAvatar(props.agent.id, file)
    props.agent.custom_avatar_url = url ?? `/api/agents/${props.agent.id}/custom-avatar?v=${Date.now()}`
    emit('toast', { text: i18nText('layout.0119'), tone: 'success' })
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText('layout.0117'), tone: 'error' })
  } finally {
    avatarBusy.value = false
  }
}

async function onResetAvatar(): Promise<void> {
  if (avatarBusy.value) return
  avatarBusy.value = true
  try {
    await resetHubAvatar(props.agent.id)
    props.agent.custom_avatar_url = null
    emit('toast', { text: i18nText('layout.0120'), tone: 'success' })
  } catch (error) {
    emit('toast', { text: error instanceof Error ? error.message : i18nText('layout.0118'), tone: 'error' })
  } finally {
    avatarBusy.value = false
  }
}
const statusLabel = computed(() => agentStatusMeta(props.agent.status).label)
const roleLabels: Record<string, string> = {
  supervisor: '主管', member: '成员', reviewer: '审查者', observer: '观察者',
}
</script>

<template>
  <div class="flex-1 overflow-y-auto feishu-scroll p-3 space-y-3 text-xs">
    <button
      type="button"
      class="min-h-10 sm:min-h-0 inline-flex items-center gap-1 text-[12px] font-medium text-[#52525B] hover:text-[#111113]"
      @click="emit('back')"
    >
      <ArrowLeft class="h-3.5 w-3.5" />{{ $t('layout.0112') }}
    </button>

    <div class="flex items-center gap-2.5 rounded-xl border border-[#E8E8EC] bg-white p-3">
      <AgentAvatar :agent-id="agent.id" :name="agent.display_name" :agent-status="agent.status" :custom-avatar-url="agent.custom_avatar_url" tone-class="bg-[#18181B] text-white" class="h-10 w-10 rounded-xl text-sm font-semibold" />
      <span class="min-w-0 flex-1">
        <span class="block truncate text-[13px] font-semibold text-[#111113]">{{ agent.display_name }}</span>
        <span class="block truncate text-[11px] text-[#8A8A93]">@{{ agent.handle }}</span>
      </span>
      <span class="flex shrink-0 flex-col items-end gap-1">
        <span class="rounded-full bg-[#F4F4F5] px-2 py-0.5 text-[10px] font-medium text-[#52525B]">{{ statusLabel }}</span>
        <span v-if="channelRole" class="text-[10px] text-[#8A8A93]">{{ roleLabels[channelRole] || channelRole }}</span>
      </span>
    </div>

    <div class="flex items-center gap-2 rounded-xl border border-[#E8E8EC] bg-white p-3">
      <span class="min-w-0 flex-1">
        <span class="block text-[12px] font-medium text-[#111113]">{{ $t('layout.0121') }}</span>
        <span class="block truncate text-[11px] text-[#8A8A93]">{{ agent.custom_avatar_url ? $t('layout.0119') : $t('layout.0122') }}</span>
      </span>
      <input ref="avatarInput" type="file" accept="image/*" class="hidden" @change="onAvatarFile" />
      <button type="button" :disabled="avatarBusy" class="inline-flex h-9 items-center gap-1 rounded-xl bg-[#18181B] px-2.5 text-[11.5px] font-medium text-white pressable disabled:opacity-50" @click="avatarInput?.click()">
        <ImageUp class="h-3.5 w-3.5" />{{ $t('layout.0117') }}
      </button>
      <button v-if="agent.custom_avatar_url" type="button" :disabled="avatarBusy" class="inline-flex h-9 items-center gap-1 rounded-xl border border-[#E4E4E8] bg-white px-2.5 text-[11.5px] font-medium text-[#52525B] pressable disabled:opacity-50 dark:hover:bg-white/10" @click="onResetAvatar">
        <RotateCcw class="h-3.5 w-3.5" />{{ $t('layout.0118') }}
      </button>
    </div>

    <AgentApiAccessPanel :agent-id="agent.id" @toast="emit('toast', $event)" />

    <template v-if="isNativeAgent">
      <NativeSchedulesSection
        :agent-id="agent.id"
        :muse-native-tasks="museNativeTasks"
        :muse-native-loading="museNativeLoading"
        @refresh-muse-tasks="emit('refreshMuseTasks')"
        @control-muse-task="emit('controlMuseTask', $event)"
        @clear-expired-muse-tasks="emit('clearExpiredMuseTasks', $event)"
      />
      <div class="border-t border-[#ECECEF] pt-3">
        <NativeActivityGoalsPane
          :agents="agents"
          :channel-id="channelId"
          :fixed-agent-id="agent.id"
          @toast="emit('toast', $event)"
        />
      </div>
    </template>
    <div v-else class="rounded-xl border border-[#E8E8EC] bg-white px-3 py-6 text-center text-[#8A8A93]">
      {{ $t('layout.0114') }}
    </div>
  </div>
</template>
