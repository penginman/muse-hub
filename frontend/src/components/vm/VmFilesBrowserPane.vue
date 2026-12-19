<script setup lang="ts">import { t as i18nText } from '@/i18n'

import { computed, nextTick, onMounted, ref, watch } from 'vue'
import { confirmDialog } from '@/composables/useConfirm'
import { ArrowUp, Download, FileArchive, FileCode2, FileText, Film, Folder, FolderPlus, Image as ImageIcon, Loader2, Pencil, Search, Trash2, Upload, X } from 'lucide-vue-next'
import { workspaceApi } from '@/api/workspace'
import { ensureDownloadTicket } from '@/api/downloadTicket'
import { classifyVmFile, formatBytes, workspaceExtApi, type VmFileKind } from '@/api/workspaceExt'
import VmFilePreviewModal from './VmFilePreviewModal.vue'
import { breadcrumbState, failText, parentOf, validName } from './vmFileUtils'
import SkeletonList from '@/components/shared/SkeletonList.vue'
import type { AgentOut, VmFileEntry } from '@/types/muse'

const props = defineProps<{ agent: AgentOut | null }>()
const emit = defineEmits<{ (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void }>()

onMounted(() => { void load() })

const ROOT_DIR = 'your_files'
const currentDir = ref(ROOT_DIR)
const entries = ref<VmFileEntry[]>([])
const loading = ref(false)
const error = ref('')
const keyword = ref('')
const uploading = ref(false)
const fileInput = ref<HTMLInputElement | null>(null)
const selected = ref<VmFileEntry | null>(null)
const previewOpen = ref(false)
const listEl = ref<HTMLElement | null>(null)
const nameAction = ref<'create' | 'rename' | null>(null)
const nameTarget = ref<VmFileEntry | null>(null)
const nameDraft = ref('')
const nameBusy = ref(false)
const nameInput = ref<HTMLInputElement | null>(null)
const scrollByDir = new Map<string, number>()
let loadSeq = 0

const crumbState = computed(() => breadcrumbState(currentDir.value))

const filtered = computed(() => {
  const query = keyword.value.trim().toLowerCase()
  const rows = [...entries.value].sort(
    (a, b) => Number(b.is_dir) - Number(a.is_dir) || a.name.localeCompare(b.name),
  )
  return query ? rows.filter((item) => item.name.toLowerCase().includes(query)) : rows
})

function notify(text: string, tone: 'info' | 'success' | 'error' = 'success'): void {
  emit('toast', { text, tone })
}

async function load(): Promise<void> {
  const agent = props.agent
  const dir = currentDir.value
  const seq = ++loadSeq
  if (!agent) {
    entries.value = []
    loading.value = false
    return
  }
  loading.value = true
  error.value = ''
  try {
    const payload = await workspaceApi.listVmFiles(agent.id, dir)
    if (seq !== loadSeq || props.agent?.id !== agent.id || currentDir.value !== dir) return
    entries.value = payload.files
  } catch (err) {
    if (seq !== loadSeq) return
    entries.value = []
    error.value = failText(err, i18nText("vm.0098"))
  } finally {
    if (seq === loadSeq) loading.value = false
  }
  await nextTick()
  if (seq === loadSeq && listEl.value) listEl.value.scrollTop = scrollByDir.get(dir) ?? 0
}

function navigate(dir: string): void {
  if (!dir) return
  if (listEl.value) scrollByDir.set(currentDir.value, listEl.value.scrollTop)
  currentDir.value = dir
  keyword.value = ''
  void load()
}

function onCrumbSelect(event: Event): void { const value = (event.target as HTMLSelectElement).value; if (value) navigate(value) }

function openEntry(item: VmFileEntry): void {
  if (item.is_dir) {
    const clean = item.path.replace(/^\/+/, '')
    navigate(clean.startsWith('workspace/your_files') ? clean.slice('workspace/'.length) : clean)
    return
  }
  selected.value = item
  previewOpen.value = true
}

async function openNameEditor(action: 'create' | 'rename', item: VmFileEntry | null = null): Promise<void> {
  nameAction.value = action
  nameTarget.value = item
  nameDraft.value = item?.name ?? ''
  await nextTick()
  const el = Array.isArray(nameInput.value) ? nameInput.value[0] : nameInput.value
  el?.focus()
  el?.select()
}

function cancelNameEditor(): void { nameAction.value = null; nameTarget.value = null; nameDraft.value = '' }

async function submitNameEditor(): Promise<void> {
  const name = nameDraft.value.trim()
  if (!name || nameBusy.value || !props.agent) return
  if (!validName(name)) { notify(i18nText("vm.0099"), 'error'); return }
  if (nameAction.value === 'rename' && name === nameTarget.value?.name) { cancelNameEditor(); return }
  nameBusy.value = true
  try {
    if (nameAction.value === 'create') await workspaceExtApi.mkdir(props.agent.id, `${currentDir.value || ROOT_DIR}/${name}`)
    else if (nameTarget.value) {
      const item = nameTarget.value
      const parent = parentOf(item.path)
      await workspaceExtApi.rename(props.agent.id, item.path, parent ? `${parent}/${name}` : name)
    }
    notify(nameAction.value === 'create' ? i18nText("vm.0100", { 0: name }) : i18nText("vm.0101", { 0: name }))
    cancelNameEditor()
    await load()
  } catch (err) {
    notify(failText(err, nameAction.value === 'create' ? i18nText("vm.0102") : i18nText("agents.0243")), 'error')
  } finally {
    nameBusy.value = false
  }
}

async function removeEntry(item: VmFileEntry): Promise<void> {
  if (!props.agent) return
  if (!await confirmDialog(i18nText("vm.0103", { 0: item.name }))) return
  try {
    await workspaceApi.deleteVmFile(props.agent.id, item.path)
    notify(i18nText("vm.0104", { 0: item.name }))
    await load()
  } catch (err) {
    notify(failText(err, i18nText("vm.0105")), 'error')
  }
}

async function onUpload(event: Event): Promise<void> {
  const input = event.target as HTMLInputElement
  const file = input.files?.[0]
  input.value = ''
  if (!props.agent || !file) return
  const root = currentDir.value ? currentDir.value.split('/')[0] : ROOT_DIR
  uploading.value = true
  try {
    await workspaceApi.uploadVmFile(props.agent.id, file, root || ROOT_DIR)
    notify(i18nText("vm.0106", { 0: file.name }))
    if (root !== currentDir.value) navigate(root)
    else await load()
  } catch (err) {
    notify(failText(err, i18nText("vm.0107")), 'error')
  } finally {
    uploading.value = false
  }
}

function fileKind(item: VmFileEntry): VmFileKind {
  return classifyVmFile(item)
}

function iconFor(item: VmFileEntry) {
  const kind = fileKind(item)
  if (kind === 'folder') return Folder
  if (kind === 'image') return ImageIcon
  if (kind === 'video') return Film
  if (kind === 'code') return FileCode2
  if (kind === 'archive') return FileArchive
  return FileText
}

function downloadUrl(item: VmFileEntry): string {
  if (!props.agent) return ''
  return item.is_dir ? workspaceApi.exportVmPathUrl(props.agent.id, item.path) : workspaceApi.downloadVmFileUrl(props.agent.id, item.path)
}

function modifiedText(item: VmFileEntry): string {
  if (!item.modified_at) return ''
  const date = new Date(item.modified_at)
  if (Number.isNaN(date.getTime())) return ''
  const pad = (n: number) => String(n).padStart(2, '0')
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}`
}

function iconClass(item: VmFileEntry): string {
  const kind = fileKind(item)
  if (kind === 'folder') return 'text-[#B45309]'
  if (kind === 'image' || kind === 'video') return 'text-[#52525B]'
  if (kind === 'code') return 'text-[#18181B]'
  if (kind === 'archive') return 'text-[#B45309]'
  return 'text-[#52525B] dark:text-[#8A8A93]'
}

watch(
  () => props.agent?.id,
  () => {
    loadSeq += 1
    currentDir.value = ROOT_DIR
    selected.value = null
    previewOpen.value = false
    keyword.value = ''
    entries.value = []
    error.value = ''
    loading.value = false
    void load()
  },
  { immediate: true },
)
</script>

<template>
  <div class="flex h-full min-h-0 flex-col gap-2">
    <div class="flex flex-wrap items-center gap-2">
      <div class="flex min-w-0 flex-1 items-center gap-1 overflow-x-auto text-[12px]">
        <button
          type="button"
          class="inline-flex h-7 w-7 max-sm:h-10 max-sm:w-10 shrink-0 items-center justify-center rounded-lg text-[#52525B] hover:bg-[#F4F4F5] disabled:opacity-40 dark:text-[#8A8A93] dark:hover:bg-white/10"
          :disabled="currentDir === ROOT_DIR"
          :title="$t('common.8663')"
          @click="navigate(parentOf(currentDir) || '')"
         :aria-label="$t('common.8663')">
          <ArrowUp class="h-3.5 w-3.5" />
        </button>
        <template v-for="(crumb, index) in crumbState.shown" :key="crumb.path">
          <span v-if="index" class="shrink-0 text-[#A1A1AA] dark:text-white/20">/</span>
          <select
            v-if="index === 1 && crumbState.hidden.length"
            class="h-7 max-sm:h-10 shrink-0 rounded bg-transparent px-1 text-[12px] text-[#52525B] hover:bg-[#F4F4F5] dark:text-[#8A8A93] dark:hover:bg-white/10"
            :title="$t('common.8794')"
            :aria-label="$t('common.8794')"
            @change="onCrumbSelect"
          >
            <option value="" disabled selected>…</option>
            <option v-for="hidden in crumbState.hidden" :key="hidden.path" :value="hidden.path">{{ hidden.name }}</option>
          </select>
          <button v-else type="button" class="h-7 max-sm:h-10 shrink-0 rounded px-1.5 py-0.5 hover:bg-[#F4F4F5] dark:hover:bg-white/10"
            :class="crumb.last ? 'font-medium text-[#111113] dark:text-[#E4E4E7]' : 'text-[#52525B] dark:text-[#8A8A93]'"
            :title="crumb.path" @click="navigate(crumb.path)">
            <span class="inline-block max-w-[10rem] truncate align-bottom">{{ crumb.name }}</span>
          </button>
        </template>
      </div>
      <div class="relative">
        <Search class="pointer-events-none absolute left-2 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-[#8A8A93]" />
        <input v-model="keyword" type="text" :placeholder="$t('common.8926')"
          class="h-7 w-[150px] rounded-lg border border-[#EAEAEF] bg-white pl-7 pr-2 text-[12px] text-[#111113] outline-none focus:border-[#18181B] dark:border-white/10 dark:bg-[#111113] dark:text-[#E4E4E7]" />
      </div>
      <a v-if="agent && currentDir" :href="workspaceApi.exportVmPathUrl(agent.id, currentDir)" @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket"
        class="inline-flex h-7 items-center gap-1 rounded-lg border border-[#EAEAEF] px-2 text-[12px] text-[#52525B] hover:bg-[#F4F4F5] dark:border-white/10 dark:text-[#8A8A93] dark:hover:bg-white/5">
        <FileArchive class="h-3.5 w-3.5" />{{ $t('vm.0108') }}</a>
      <button type="button" class="inline-flex h-7 items-center gap-1 rounded-lg bg-[#F4F4F6] px-2 text-[12px] font-medium text-[#18181B] hover:bg-[#E4E4E8] dark:bg-[#18181B]/15 dark:text-[#D4D4D8] dark:hover:bg-[#18181B]/25" @click="openNameEditor('create')">
        <FolderPlus class="h-3.5 w-3.5" />{{ $t('vm.0109') }}</button>
      <button type="button" class="inline-flex h-7 items-center gap-1 rounded-lg bg-[#18181B] px-2 text-[12px] font-medium text-white hover:bg-[#2A2A2E] disabled:opacity-50" :disabled="uploading" @click="fileInput?.click()">
        <Loader2 v-if="uploading" class="h-3.5 w-3.5 animate-spin" />
        <Upload v-else class="h-3.5 w-3.5" />{{ $t('vm.0110') }}</button>
      <input ref="fileInput" type="file" class="hidden" @change="onUpload" />
    </div>

    <div v-if="error" class="flex items-center gap-2 rounded-lg bg-[#FEF2F2] px-3 py-2 text-[12px] text-[#B42318] dark:bg-[#B42318]/15 dark:text-[#FCA5A5]"><X class="h-3.5 w-3.5" /> {{ error }}</div>

    <div ref="listEl" class="min-h-0 flex-1 overflow-y-auto rounded-xl border border-[#EAEAEF] bg-white p-2 dark:border-white/10 dark:bg-[#111113]">
      <div v-if="nameAction === 'create'" class="mb-1 flex items-center gap-2 rounded-lg bg-[#F4F4F6] px-2 py-1.5 dark:bg-[#18181B]/20"><input ref="nameInput" v-model="nameDraft" type="text" :placeholder="$t('common.9059')" :aria-label="$t('common.9059')" class="h-7 min-w-0 flex-1 rounded-lg border border-[#18181B] bg-white px-2 text-[12px] text-[#111113] outline-none dark:border-white/20 dark:bg-[#111113] dark:text-[#E4E4E7]" @keydown.enter.prevent="submitNameEditor" @keydown.esc.prevent="cancelNameEditor" /><button type="button" :disabled="nameBusy || !nameDraft.trim()" class="rounded-lg bg-[#18181B] px-2 py-1 text-[12px] text-white disabled:opacity-40" @click="submitNameEditor">{{ $t('agents.0777') }}</button><button type="button" class="rounded-lg px-2 py-1 text-[12px] text-[#52525B] hover:bg-[#E4E4E8] dark:text-[#8A8A93] dark:hover:bg-white/10" @click="cancelNameEditor">{{ $t('agents.0048') }}</button></div>
      <SkeletonList v-if="loading" :rows="5" />
      <div v-else-if="!filtered.length" class="flex h-32 flex-col items-center justify-center gap-1 text-[12px] text-[#8A8A93] dark:text-[#8A8A93]">
        <Folder class="h-6 w-6" />{{ keyword ? $t('vm.0111') : $t('vm.0112') }}
      </div>
      <template v-else>
        <button
          v-for="item in filtered"
          :key="item.path"
          type="button"
          class="group flex w-full items-center gap-2 rounded-lg border border-transparent px-2 py-1.5 text-left hover:border-[#18181B]/50 hover:bg-[#F7F7F8] dark:hover:border-[#18181B]/40 dark:hover:bg-[#18181B]/10"
          @click="openEntry(item)"
        >
          <component :is="iconFor(item)" class="h-4 w-4 shrink-0" :class="iconClass(item)" />
          <input v-if="nameAction === 'rename' && nameTarget?.path === item.path" ref="nameInput" v-model="nameDraft" type="text" :disabled="nameBusy" :aria-label="$t('common.9193')" class="min-w-0 flex-1 rounded-lg border border-[#18181B] bg-white px-2 py-0.5 text-[12px] text-[#111113] outline-none dark:border-white/20 dark:bg-[#18181B]/30 dark:text-[#E4E4E7]" @click.stop @keydown.space.stop @keyup.space.stop @keydown.enter.prevent="submitNameEditor" @keydown.esc.prevent="cancelNameEditor" />
          <span v-else class="min-w-0 flex-1 truncate text-[12px] text-[#111113] dark:text-[#E4E4E7]" :title="item.path">{{ item.name }}</span>
          <span class="hidden w-[76px] shrink-0 text-right text-[11px] tabular-nums text-[#8A8A93] sm:inline">{{ item.is_dir ? $t('vm.0113') : formatBytes(item.size) }}</span>
          <span class="hidden w-[118px] shrink-0 text-right text-[11px] tabular-nums text-[#8A8A93] md:inline">{{ modifiedText(item) }}</span>
          <span v-if="currentDir" class="flex shrink-0 items-center gap-0.5 opacity-100 transition sm:opacity-0 sm:group-hover:opacity-100">
            <a v-if="!item.is_dir" :href="downloadUrl(item)" download @mouseenter="ensureDownloadTicket" @focus="ensureDownloadTicket" @pointerdown="ensureDownloadTicket" :title="$t('agents.0369')" class="rounded p-1 text-[#52525B] hover:bg-[#F4F4F6] hover:text-[#18181B] dark:text-[#8A8A93] dark:hover:bg-white/10" @click.stop><Download class="h-3.5 w-3.5" /></a>
            <span class="cursor-pointer rounded p-1 text-[#52525B] hover:bg-[#F4F4F6] hover:text-[#18181B] dark:text-[#8A8A93] dark:hover:bg-white/10" :title="$t('agents.0273')" @click.stop="openNameEditor('rename', item)"><Pencil class="h-3.5 w-3.5" /></span>
            <span class="cursor-pointer rounded p-1 text-[#52525B] hover:bg-[#FEF2F2] hover:text-[#B42318] dark:text-[#8A8A93] dark:hover:bg-[#B42318]/15" :title="$t('agents.0270')" @click.stop="removeEntry(item)"><Trash2 class="h-3.5 w-3.5" /></span>
          </span>
        </button>
      </template>
    </div>

    <VmFilePreviewModal v-if="previewOpen && selected" :agent="agent" :entry="selected" @close="previewOpen = false"
      @toast="(payload) => emit('toast', payload)" @saved="load()" />
  </div>
</template>
