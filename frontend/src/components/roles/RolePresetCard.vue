<script setup lang="ts">
import { computed, ref } from 'vue'
import { Check, ChevronDown, Copy, Download, Trash2, UsersRound } from 'lucide-vue-next'
import { roleMeta } from '@/constants/workflowIcons'
import type { RolePreset } from '@/constants/rolePresets'
import type { AgentOut } from '@/types/muse'
import { agentRoleTags, normalizeRoleTag } from './rolePlaybookCoverage'
import { downloadRoleMarkdown } from '@/utils/roleMd'
import RoleBulkApplyModal from './RoleBulkApplyModal.vue'

const props = defineProps<{ preset: RolePreset; agents: AgentOut[]; selectedId: number; applying: boolean }>()
const emit = defineEmits<{
  (e: 'clone'): void
  (e: 'remove'): void
  (e: 'apply'): void
  (e: 'select', agentId: number): void
}>()

const expanded = ref(false)
const bulkOpen = ref(false)
const meta = computed(() => roleMeta(props.preset.role))
const members = computed(() => props.agents.filter((a) => agentRoleTags(a).includes(normalizeRoleTag(props.preset.role))).length)
</script>

<template>
  <article class="rounded-2xl bg-white border border-[#EAEAEF] hover:border-[#C7C7D1] transition-colors flex flex-col" data-testid="preset-card">
    <header class="px-4 pt-4 flex items-start gap-3">
      <span class="w-10 h-10 rounded-xl bg-[#F4F4F5] text-[#52525B] flex items-center justify-center shrink-0"><component :is="meta.icon" class="w-5 h-5" /></span>
      <div class="min-w-0 flex-1">
        <div class="flex items-center gap-1.5 min-w-0">
          <h3 class="text-[15px] font-semibold text-[#111113] truncate">{{ preset.label }}</h3>
          <span v-if="preset.custom" class="px-1.5 py-0.5 rounded-md bg-[#F4F4F5] text-[#52525B] text-[10px] shrink-0">{{ $t('roles.0129') }}</span>
        </div>
        <div class="mt-0.5 flex items-center gap-1.5 text-[11px] text-[#8A8A93]">
          <span class="font-mono">{{ preset.role }}</span>
          <span v-if="members" class="text-emerald-700 dark:text-emerald-400">· {{ members }}{{ $t('roles.0217') }}</span>
        </div>
      </div>
      <div class="flex items-center shrink-0 -mr-1.5">
        <button type="button" :title="$t('roles.0242')" :aria-label="$t('roles.0242')" class="w-10 h-10 sm:w-8 sm:h-8 rounded-lg pressable text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] flex items-center justify-center" @click="downloadRoleMarkdown(preset)"><Download class="w-3.5 h-3.5" /></button>
        <button type="button" :title="$t('common.5713')" :aria-label="$t('common.5713')" class="w-10 h-10 sm:w-8 sm:h-8 rounded-lg pressable text-[#8A8A93] hover:text-[#111113] hover:bg-[#F4F4F5] flex items-center justify-center" @click="emit('clone')"><Copy class="w-3.5 h-3.5" /></button>
        <button v-if="preset.custom" type="button" :title="$t('common.5819')" :aria-label="$t('common.5819')" class="w-10 h-10 sm:w-8 sm:h-8 rounded-lg pressable text-[#8A8A93] hover:text-red-600 hover:bg-[#FFF1F0] flex items-center justify-center" @click="emit('remove')"><Trash2 class="w-3.5 h-3.5" /></button>
      </div>
    </header>

    <div class="px-4 pt-2.5 pb-3.5 space-y-3 text-xs flex-1">
      <p class="text-[#52525B] leading-relaxed">{{ preset.tagline }}</p>
      <div class="flex flex-wrap gap-1.5">
        <span v-for="tag in preset.tags" :key="tag" class="px-2 py-0.5 rounded-md bg-[#F4F4F5] text-[#52525B] text-[11px]">{{ tag }}</span>
      </div>
      <ol v-if="preset.workflow?.length" class="relative space-y-2 pl-0.5">
        <li v-for="(step, index) in preset.workflow" :key="index" class="relative flex gap-2.5">
          <span v-if="index < preset.workflow.length - 1" class="absolute left-[9px] top-5 bottom-[-10px] w-px bg-[#EAEAEF]" />
          <span class="relative z-[1] w-[19px] h-[19px] rounded-full border border-[#E4E4E8] bg-white text-[#52525B] text-[10px] font-semibold flex items-center justify-center shrink-0 tabular-nums">{{ index + 1 }}</span>
          <span class="text-[#52525B] leading-[19px]">{{ step }}</span>
        </li>
      </ol>
      <div>
        <button type="button" class="inline-flex items-center gap-1 min-h-10 sm:min-h-0 text-[11px] text-[#52525B] hover:text-[#111113]" @click="expanded = !expanded">
          <ChevronDown class="w-3.5 h-3.5 transition-transform" :class="{ 'rotate-180': expanded }" />{{ expanded ? $t('roles.0218') : $t('roles.0219') }}
        </button>
        <pre v-if="expanded || !preset.workflow?.length" class="mt-2 max-h-56 overflow-y-auto feishu-scroll whitespace-pre-wrap break-words font-sans text-[11px] text-[#52525B] leading-relaxed bg-[#F7F7F8] p-3 rounded-xl border border-[#EAEAEF]" :class="{ 'line-clamp-4': !expanded }">{{ preset.prompt }}</pre>
      </div>
    </div>

    <footer class="px-4 py-3 border-t border-[#EAEAEF] bg-white flex items-center gap-2 text-xs">
      <button type="button" data-testid="bulk-apply-preset" :title="$t('roles.0248')" :aria-label="$t('roles.0248')" class="h-11 sm:h-10 w-11 sm:w-10 rounded-xl border border-[#E4E4E8] bg-white text-[#52525B] hover:text-[#111113] flex items-center justify-center shrink-0 pressable" @click="bulkOpen = true"><UsersRound class="w-4 h-4" /></button>
      <select :value="selectedId" :aria-label="$t('common.5926')" class="flex-1 min-w-0 h-11 sm:h-10 px-2.5 rounded-xl border border-[#E4E4E8] bg-white text-[#111113] text-[16px] sm:text-xs outline-none focus:border-[#C7C7D1]" @change="emit('select', Number(($event.target as HTMLSelectElement).value))">
        <option v-if="agents.length === 0" :value="0">{{ $t('roles.0220') }}</option>
        <option v-for="a in agents" :key="a.id" :value="a.id">{{ a.display_name }} (@{{ a.handle }})</option>
      </select>
      <button type="button" data-testid="apply-preset" :disabled="agents.length === 0 || applying" class="h-11 sm:h-10 px-3 rounded-xl bg-[#18181B] pressable hover:bg-[#27272A] disabled:opacity-50 text-white font-medium shrink-0 inline-flex items-center gap-1 whitespace-nowrap" @click="emit('apply')">
        <Check class="w-3.5 h-3.5" />{{ applying ? $t('roles.0221') : $t('roles.0222') }}
      </button>
    </footer>
    <RoleBulkApplyModal v-if="bulkOpen" :preset="preset" :agents="agents" @close="bulkOpen = false" />
  </article>
</template>
