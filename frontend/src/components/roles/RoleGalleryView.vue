<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { confirmDialog } from '@/composables/useConfirm'
import { Plus, ChevronDown, Search, Settings2, UsersRound, Workflow } from 'lucide-vue-next'
import { agentApi } from '@/api/agents'
import { workspaceApi } from '@/api/workspace'
import { rolePresetApi } from '@/api/role-presets'
import { ApiError } from '@/api/client'
import { getRolePresets, loadCustomRolePresets, saveCustomRolePresets, type RolePreset } from '@/constants/rolePresets'
import type { AgentOut } from '@/types/muse'
import type { ChannelOut } from '@/types/channels'
import type { RolePresetOut } from '@/types/roles'
import RoleCardCreator from './RoleCardCreator.vue'
import PlaybookGalleryPane from './PlaybookGalleryPane.vue'
import RolePresetCard from './RolePresetCard.vue'
import RoleMdImportButton from './RoleMdImportButton.vue'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import { readRoleFilters, roleCategoryLabel, writeRoleFilters } from './roleFilterStore'
import '../tasks/polishDarkGuards.css'
const props = defineProps<{ agents: AgentOut[]; channels?: ChannelOut[] }>()
const emit = defineEmits<{
  (e: 'applied', msg: string): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
  (e: 'openChannel', channelId: number): void
}>()
const serverPresets = ref<RolePreset[]>([])
const legacyPresets = ref<RolePreset[]>([])
const targetByCard = ref<Record<string, number>>({})
const applyingKey = ref('')
const saving = ref(false)
const syncing = ref(false)
const loading = ref(false)
const loadError = ref('')
const scrollEl = ref<HTMLElement | null>(null)
let loadSeq = 0
const burnSoul = ref(false)
const backupBeforeBurn = ref(true)
const identityVibe = ref('')
const burnOpen = ref(false)
const creatorOpen = ref(false)
const creatorInitial = ref<RolePreset | null>(null)
const savedFilters = readRoleFilters()
const query = ref(savedFilters.query)
const activeRole = ref(savedFilters.role)
const activeTag = ref(savedFilters.tag)
const activeTab = ref<'roles' | 'playbooks'>('roles')
watch([query, activeRole, activeTag], () => writeRoleFilters({ query: query.value, role: activeRole.value, tag: activeTag.value }))
const allPresets = computed(() => {
  const seen = new Set<string>()
  return [...serverPresets.value, ...getRolePresets()].filter((p) => {
    if (seen.has(p.key)) return false
    seen.add(p.key)
    return true
  })
})
const roleOptions = computed(() => [...new Set(allPresets.value.map((p) => p.role))].filter(Boolean).map((value) => ({ value, label: allPresets.value.find((p) => p.role === value)?.label || value })))
const categories = computed(() => {
  const roles: string[] = []
  for (const p of allPresets.value) if (!roles.includes(p.role)) roles.push(p.role)
  return roles.map((role) => ({ key: role, label: roleCategoryLabel(role) }))
})
const allTags = computed(() => {
  const tags: string[] = []
  for (const p of allPresets.value) for (const tag of p.tags) if (!tags.includes(tag)) tags.push(tag)
  return tags.slice(0, 12)
})
const filteredPresets = computed(() => {
  const q = query.value.trim().toLowerCase()
  return allPresets.value.filter((p) => {
    if (activeRole.value && p.role !== activeRole.value) return false
    if (activeTag.value && !p.tags.includes(activeTag.value)) return false
    if (!q) return true
    return [p.label, p.role, p.tagline, ...p.tags].join(' ').toLowerCase().includes(q)
  })
})
async function loadPresets() {
  const seq = ++loadSeq
  loading.value = true
  loadError.value = ''
  try {
    const page = await rolePresetApi.list()
    if (seq !== loadSeq) return
    serverPresets.value = page.items.map(toRolePreset)
  } catch (err) {
    if (seq !== loadSeq) return
    loadError.value = err instanceof ApiError ? err.message : i18nText("roles.0183")
  } finally {
    if (seq === loadSeq) loading.value = false
  }
}
onMounted(() => {
  legacyPresets.value = loadCustomRolePresets()
  void loadPresets()
})
function toRolePreset(out: RolePresetOut): RolePreset {
  return {
    key: out.key, label: out.label, role: out.role, defaultName: out.default_name,
    tagline: out.tagline, tags: out.tags, accent: out.accent || '#7A7A85', prompt: out.prompt,
    custom: true, serverId: out.id,
  }
}
function selectedAgentId(key: string): number {
  const chosen = targetByCard.value[key]
  return chosen && props.agents.some((a) => a.id === chosen) ? chosen : props.agents[0]?.id || 0
}
async function applyCardToAgent(preset: RolePreset) {
  const target = props.agents.find((a) => a.id === selectedAgentId(preset.key))
  if (!target) {
    emit('toast', { text: i18nText("roles.0184"), tone: 'error' })
    return
  }
  if (applyingKey.value) return
  const scrollTop = scrollEl.value?.scrollTop ?? 0
  applyingKey.value = preset.key
  try {
    await agentApi.update(target.id, { role: preset.role })
    let soulMsg = ''
    if (burnSoul.value && target.transport === 'muse_direct') {
      const vibe = identityVibe.value.trim()
      try {
        const res = await workspaceApi.burnPersona(target.id, {
          label: preset.label, role: preset.role, tagline: preset.tagline, prompt: preset.prompt,
          backup_before_burn: backupBeforeBurn.value,
          write_team_rules: true,
          ...(vibe ? { vibe } : {}),
        })
        soulMsg = res.backups?.length ? i18nText("roles.0185", { 0: res.backups.length }) : i18nText("roles.0186")
      } catch (err) {
        const reason = err instanceof ApiError ? err.message : i18nText("roles.0187")
        soulMsg = i18nText("roles.0188", { 0: reason })
        emit('toast', { text: i18nText("roles.0189", { 0: reason }), tone: 'error' })
      }
    }
    emit('applied', i18nText("roles.0190", { 0: preset.label, "1": target.handle, "2": target.display_name, "3": soulMsg }))
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("roles.0191"), tone: 'error' })
  } finally {
    applyingKey.value = ''
    await nextTick()
    if (scrollEl.value) scrollEl.value.scrollTop = scrollTop
  }
}
async function createCard(payload: { label: string; role: string; tagline: string; tags: string[]; prompt: string }) {
  if (saving.value) return
  saving.value = true
  try {
    const created = await rolePresetApi.create({
      key: `custom-${Date.now()}`, ...payload, default_name: `${payload.label} Muse`.slice(0, 64), accent: '#7A7A85',
    })
    serverPresets.value = [toRolePreset(created), ...serverPresets.value]
    creatorOpen.value = false
    creatorInitial.value = null
    emit('applied', i18nText("roles.0192", { 0: created.label }))
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("roles.0193"), tone: 'error' })
  } finally {
    saving.value = false
  }
}
function cloneCard(preset: RolePreset) {
  creatorInitial.value = preset
  creatorOpen.value = true
}
async function deleteCustomCard(preset: RolePreset) {
  if (!preset.serverId || !await confirmDialog(i18nText("roles.0194", { 0: preset.label }))) return
  try {
    await rolePresetApi.remove(preset.serverId)
    serverPresets.value = serverPresets.value.filter((p) => p.serverId !== preset.serverId)
    emit('applied', i18nText("roles.0195", { 0: preset.label }))
  } catch (err) {
    emit('toast', { text: err instanceof ApiError ? err.message : i18nText("roles.0196"), tone: 'error' })
  }
}
function safeKey(raw: string): string {
  const base = raw.replace(/[^A-Za-z0-9_-]/g, '-').replace(/^[^A-Za-z0-9]+/, '')
  return (base || `custom-${Date.now()}`).slice(0, 64)
}
function legacyBody(card: RolePreset, key: string) {
  return {
    key, label: card.label.slice(0, 64), role: (card.role || 'member').slice(0, 32),
    default_name: (card.defaultName || `${card.label} Muse`).slice(0, 64),
    tagline: (card.tagline || '').slice(0, 255), tags: card.tags.map((t) => t.slice(0, 32)).slice(0, 20),
    accent: card.accent && card.accent.length <= 32 ? card.accent : '#7A7A85',
    prompt: (card.prompt || '').slice(0, 20000),
  }
}
async function syncLegacy() {
  if (syncing.value) return
  syncing.value = true
  const failed: RolePreset[] = []
  let done = 0
  for (const card of legacyPresets.value) {
    const key = safeKey(card.key)
    if (serverPresets.value.some((p) => p.key === key)) continue
    try {
      const created = await rolePresetApi.create(legacyBody(card, key))
      serverPresets.value = [toRolePreset(created), ...serverPresets.value]
      done += 1
    } catch {
      failed.push(card)
    }
  }
  legacyPresets.value = failed
  saveCustomRolePresets(failed)
  syncing.value = false
  if (failed.length) {
    emit('toast', { text: i18nText("roles.0197", { 0: done, "1": failed.length }), tone: 'error' })
    return
  }
  emit('applied', i18nText("roles.0198", { 0: done }))
}
function openRolesFor(tag: string) { activeTab.value = 'roles'; activeRole.value = tag; query.value = '' }
function onRoleMdImported(out: RolePresetOut) {
  serverPresets.value = [toRolePreset(out), ...serverPresets.value]
  emit('applied', i18nText("roles.0245", { 0: out.label }))
}
</script>
<template>
  <main class="flex-1 min-w-0 flex flex-col bg-[#F7F7F8] overflow-hidden">
    <header class="h-14 px-3.5 sm:px-6 bg-white border-b border-[#EAEAEF] flex items-center justify-between gap-2 shrink-0">
      <div class="min-w-0 flex-1 flex items-center gap-2.5">
        <h1 class="hidden lg:block text-[15px] font-semibold text-[#111113] tracking-[-0.01em] truncate">{{ $t('roles.0199') }}</h1>
        <div class="inline-flex items-center p-0.5 rounded-xl bg-[#F1F1F3] shrink-0" role="tablist" :aria-label="$t('common.5299')">
          <button type="button" role="tab" :aria-selected="activeTab === 'roles'" class="h-10 sm:h-8 px-2.5 sm:px-3 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 whitespace-nowrap pressable transition-colors" :class="activeTab === 'roles' ? 'bg-white text-[#111113] shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#52525B] hover:text-[#111113]'" @click="activeTab = 'roles'"><UsersRound class="w-3.5 h-3.5" />{{ $t('roles.0200') }}</button>
          <button type="button" role="tab" :aria-selected="activeTab === 'playbooks'" class="h-10 sm:h-8 px-2.5 sm:px-3 rounded-lg text-xs font-medium inline-flex items-center gap-1.5 whitespace-nowrap pressable transition-colors" :class="activeTab === 'playbooks' ? 'bg-white text-[#111113] shadow-[0_1px_2px_rgba(0,0,0,0.06)]' : 'text-[#52525B] hover:text-[#111113]'" @click="activeTab = 'playbooks'"><Workflow class="w-3.5 h-3.5" />{{ $t('roles.0201') }}</button>
        </div>
      </div>
      <div class="flex items-center gap-1.5 shrink-0 relative">
        <button type="button" :aria-label="$t('roles.0202')" class="h-10 sm:h-8 px-2.5 rounded-xl border border-[#E4E4E8] bg-white text-[#52525B] hover:text-[#111113] text-xs inline-flex items-center gap-1 whitespace-nowrap pressable" @click="burnOpen = !burnOpen">
          <Settings2 class="w-4 h-4 sm:w-3.5 sm:h-3.5" /><span class="hidden sm:inline">{{ $t('roles.0202') }}</span><ChevronDown class="hidden sm:block w-3 h-3" />
        </button>
        <div v-if="burnOpen" class="fixed inset-0 z-10" @click="burnOpen = false" />
        <div v-if="burnOpen" class="absolute right-0 top-11 z-20 w-64 p-3 rounded-xl bg-white border border-[#EAEAEF] shadow-xl space-y-2 text-xs">
          <label class="flex items-start gap-2 cursor-pointer"><input v-model="burnSoul" type="checkbox" class="mt-0.5" /><span>{{ $t('roles.0203') }}<br /><span class="text-[11px] text-[#8A8A93]">{{ $t('roles.0204') }}</span></span></label>
          <label v-if="burnSoul" class="flex items-start gap-2 cursor-pointer"><input v-model="backupBeforeBurn" type="checkbox" class="mt-0.5" /><span>{{ $t('roles.0205') }}</span></label>
          <label v-if="burnSoul" class="block space-y-1 text-[11px] text-[#8A8A93]">
            <span class="break-words">{{ $t('roles.0206') }}</span>
            <input v-model="identityVibe" maxlength="120" :placeholder="$t('roles.0232')" class="w-full rounded-lg border border-[#E4E4E8] px-2 py-1.5 text-[16px] sm:text-xs text-[#111113] outline-none focus:border-[#C7C7D1]" />
          </label>
        </div>
        <RoleMdImportButton v-if="activeTab === 'roles'" @imported="onRoleMdImported" @toast="emit('toast', $event)" />
        <button v-if="activeTab === 'roles'" type="button" :aria-label="$t('common.5401')" class="h-10 sm:h-8 px-2.5 sm:px-3 rounded-xl bg-[#18181B] hover:bg-[#27272A] text-white text-xs font-medium inline-flex items-center gap-1 whitespace-nowrap pressable" @click="creatorInitial = null; creatorOpen = true">
          <Plus class="w-4 h-4 sm:w-3.5 sm:h-3.5" /><span class="hidden sm:inline">{{ $t('roles.0207') }}</span>
        </button>
      </div>
    </header>
    <template v-if="activeTab === 'roles'">
      <div class="px-3.5 sm:px-6 pt-4 pb-1 shrink-0">
        <div class="max-w-[1200px] mx-auto space-y-2">
          <label class="flex items-center gap-2 h-10 sm:h-9 px-3 rounded-xl bg-white border border-[#E6E6EA] focus-within:border-[#C7C7D1] max-w-md">
            <Search class="w-4 h-4 text-[#8A8A93] shrink-0" />
            <input v-model="query" type="search" :placeholder="$t('roles.0233')" class="flex-1 min-w-0 bg-transparent outline-none text-[15px] sm:text-xs text-[#111113] placeholder:text-[#8A8A93]" />
          </label>
          <div class="flex gap-1.5 overflow-x-auto no-scrollbar pb-0.5" role="group" :aria-label="$t('common.5504')">
            <button type="button" data-testid="role-cat-all" class="shrink-0 h-10 sm:h-8 px-3.5 rounded-full text-xs font-medium whitespace-nowrap pressable" :class="activeRole === '' ? 'bg-[#18181B] text-white' : 'bg-white text-[#52525B] border border-[#E4E4E8] hover:border-[#C7C7D1]'" @click="activeRole = ''">{{ $t('roles.0208') }}</button>
            <button v-for="c in categories" :key="c.key" type="button" :data-testid="'role-cat-' + c.key" class="shrink-0 h-10 sm:h-8 px-3.5 rounded-full text-xs font-medium whitespace-nowrap pressable" :class="activeRole === c.key ? 'bg-[#18181B] text-white' : 'bg-white text-[#52525B] border border-[#E4E4E8] hover:border-[#C7C7D1]'" @click="activeRole = c.key">{{ c.label }}</button>
          </div>
          <div class="flex gap-1.5 overflow-x-auto no-scrollbar pb-0.5" role="group" :aria-label="$t('common.5608')">
            <button type="button" data-testid="role-tag-all" class="shrink-0 h-10 sm:h-8 px-3.5 rounded-full text-xs font-medium whitespace-nowrap pressable" :class="activeTag === '' ? 'bg-[#18181B] text-white' : 'bg-white text-[#52525B] border border-[#E4E4E8] hover:border-[#C7C7D1]'" @click="activeTag = ''">{{ $t('roles.0209') }}</button>
            <button v-for="tag in allTags" :key="tag" type="button" :title="tag" :data-testid="'role-tag-' + tag" class="shrink-0 max-w-[12rem] truncate h-10 sm:h-8 px-3.5 rounded-full text-xs font-medium whitespace-nowrap pressable" :class="activeTag === tag ? 'bg-[#18181B] text-white' : 'bg-white text-[#52525B] border border-[#E4E4E8] hover:border-[#C7C7D1]'" @click="activeTag = tag">{{ tag }}</button>
          </div>
        </div>
      </div>
      <div ref="scrollEl" data-testid="role-scroll" class="flex-1 overflow-y-auto feishu-scroll px-3.5 sm:px-6 pb-6">
        <div class="max-w-[1200px] mx-auto space-y-4">
          <div v-if="legacyPresets.length" class="flex flex-col sm:flex-row sm:items-center gap-2 p-3 rounded-2xl bg-white border border-[#EAEAEF] text-xs text-[#52525B]">
            <span class="flex-1">{{ $t('roles.0210') }}{{ legacyPresets.length }}{{ $t('roles.0211') }}</span>
            <button type="button" class="h-10 px-3 rounded-xl bg-[#18181B] text-white font-medium disabled:opacity-50 shrink-0" :disabled="syncing" @click="syncLegacy">{{ syncing ? $t('roles.0212') : $t('roles.0213') }}</button>
          </div>
          <div v-if="loadError" class="flex flex-col sm:flex-row sm:items-center gap-2 p-3 rounded-2xl bg-[#FFF1F0] border border-[#FFD6D4] text-xs text-red-700 dark:text-red-400">
            <span class="flex-1 min-w-0 break-words">{{ $t('roles.0214') }}{{ loadError }}</span>
            <button type="button" class="h-10 px-3 rounded-xl border border-[#FFD6D4] bg-white font-medium shrink-0" :disabled="loading" @click="loadPresets">{{ loading ? $t('roles.0215') : $t('agents.0163') }}</button>
          </div>
          <SkeletonList v-if="loading" :rows="6" />
          <div v-else-if="filteredPresets.length === 0" class="py-10 text-center text-xs text-[#8A8A93] space-y-3">
            <p>{{ $t('roles.0216') }}</p>
            <button type="button" class="h-10 px-4 rounded-xl border border-[#E4E4E8] bg-white text-[#111113] text-xs" @click="query = ''; activeRole = ''; activeTag = ''">{{ $t('agents.0126') }}</button>
          </div>
          <div v-else class="grid grid-cols-1 md:grid-cols-2 xl:grid-cols-3 gap-4">
            <RolePresetCard
              v-for="p in filteredPresets"
              :key="p.key"
              :preset="p"
              :agents="agents"
              :selected-id="selectedAgentId(p.key)"
              :applying="applyingKey === p.key"
              @clone="cloneCard(p)"
              @remove="deleteCustomCard(p)"
              @apply="applyCardToAgent(p)"
              @select="targetByCard[p.key] = $event"
            />
          </div>
        </div>
      </div>
    </template>
    <PlaybookGalleryPane v-else :channels="channels" :agents="agents" :role-options="roleOptions" @toast="emit('toast', $event)" @openChannel="emit('openChannel', $event)" @open-roles="openRolesFor" />
    <RoleCardCreator :open="creatorOpen" :initial="creatorInitial" :saving="saving" @close="creatorOpen = false" @submit="createCard" />
  </main>
</template>
