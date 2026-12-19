<script setup lang="ts">
import { computed } from 'vue'
import { ChevronRight } from 'lucide-vue-next'
import { channelApi } from '@/api/channels'
import AgentAvatar from '@/components/shared/AgentAvatar.vue'
import type { ChannelOut } from '@/types/muse'

const props = defineProps<{ channel: ChannelOut | null }>()
const emit = defineEmits<{
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'changed'): void
  (e: 'openAgent', agentId: number): void
}>()

const roles = [
  { value: 'supervisor', label: '主管' },
  { value: 'member', label: '成员' },
  { value: 'reviewer', label: '审查者' },
  { value: 'observer', label: '观察者' },
]
const members = computed(() => props.channel?.members || [])

async function setRole(agentId: number, autoReply: boolean, role: string) {
  if (!props.channel) return
  await channelApi.updateMember(props.channel.id, agentId, role === 'observer' ? false : autoReply, role)
  emit('toast', { text: '频道角色已更新', tone: 'success' })
  emit('changed')
}

async function setDefault(value: string) {
  if (!props.channel) return
  await channelApi.update(props.channel.id, {
    default_agent_id: value ? Number(value) : null,
  })
  emit('toast', { text: '默认主管已更新：不 @ 时由主管接话', tone: 'success' })
  emit('changed')
}
</script>

<template>
  <div class="flex-1 overflow-y-auto p-3 space-y-3 text-[13px]">
    <div class="rounded-xl border border-[#E8E8EC] bg-white p-3">
      <div class="font-medium text-[#111113]">默认主管</div>
      <p class="mt-0.5 text-[11px] text-[#8A8A93]">不 @ 任何人时由默认主管接话，再由主管分发任务。</p>
      <select
        class="mt-2 w-full rounded-lg border border-[#E4E4E8] bg-white px-2.5 py-2"
        :value="channel?.default_agent_id ?? ''"
        @change="setDefault(($event.target as HTMLSelectElement).value)"
      >
        <option value="">未设置（按主管角色判定；都没有则无主管）</option>
        <option v-for="m in members" :key="m.agent_id" :value="m.agent_id">
          {{ m.display_name }}（@{{ m.handle }}）
        </option>
      </select>
    </div>
    <div v-for="m in members" :key="m.agent_id" class="rounded-xl border border-[#E8E8EC] bg-white p-3 flex items-center gap-2">
      <button
        type="button"
        class="flex min-w-0 flex-1 items-center gap-2 text-left"
        :title="$t('layout.0113')"
        :aria-label="`${$t('layout.0113')}: ${m.display_name}`"
        @click="emit('openAgent', m.agent_id)"
      >
        <AgentAvatar :agent-id="m.agent_id" :name="m.display_name" :custom-avatar-url="m.custom_avatar_url" tone-class="bg-[#18181B] text-white" class="h-9 w-9 rounded-lg text-xs font-semibold" />
        <span class="min-w-0 flex-1">
          <span class="block font-medium text-[#111113] truncate">{{ m.display_name }}</span>
          <span class="block text-[11px] text-[#8A8A93]">@{{ m.handle }}</span>
        </span>
        <ChevronRight class="h-4 w-4 shrink-0 text-[#A1A1AA]" />
      </button>
      <select
        class="rounded-lg border border-[#E4E4E8] bg-white px-2 py-1.5 shrink-0"
        :value="m.channel_role || 'member'"
        @change="setRole(m.agent_id, m.auto_reply, ($event.target as HTMLSelectElement).value)"
      >
        <option v-for="role in roles" :key="role.value" :value="role.value">{{ role.label }}</option>
      </select>
    </div>
    <p v-if="!members.length" class="text-[#8A8A93]">本频道还没有成员。</p>
  </div>
</template>
