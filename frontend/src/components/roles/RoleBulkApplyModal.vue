<script setup lang="ts">
import { computed, ref } from 'vue'
import { X } from 'lucide-vue-next'
import { ApiError } from '@/api/client'
import { rolePresetApi } from '@/api/role-presets'
import { t as i18nText } from '@/i18n'
import { useOverlayLayer } from '@/components/layout/overlayLayer'
import type { AgentOut } from '@/types/muse'
import type { RolePreset } from '@/constants/rolePresets'

const props = defineProps<{ preset: RolePreset; agents: AgentOut[] }>()
const emit = defineEmits<{ (e: 'close'): void }>()
const dialogRoot = ref<HTMLElement | null>(null)
useOverlayLayer({ isOpen: () => true, root: () => dialogRoot.value, dismiss: () => emit('close') })

const eligible = computed(() => props.agents.filter((a) => a.transport === 'muse_direct' && a.has_muse_cookie))
const selected = ref<number[]>([])
const applying = ref(false)
const error = ref('')
const done = ref('')
const allSelected = computed(() => eligible.value.length > 0 && eligible.value.every((a) => selected.value.includes(a.id)))

function toggle(id: number) {
  selected.value = selected.value.includes(id) ? selected.value.filter((x) => x !== id) : [...selected.value, id]
}

function toggleAll() {
  selected.value = allSelected.value ? [] : eligible.value.map((a) => a.id)
}

async function submit() {
  if (!selected.value.length || applying.value) return
  applying.value = true
  error.value = ''
  try {
    const res = await rolePresetApi.apply({
      agent_ids: selected.value, label: props.preset.label, role: props.preset.role,
      tagline: props.preset.tagline, prompt: props.preset.prompt,
    })
    done.value = i18nText('roles.0256', { 0: res.count })
  } catch (err) {
    error.value = i18nText('roles.0257', { 0: err instanceof ApiError ? err.message : i18nText('roles.0260') })
  } finally {
    applying.value = false
  }
}
</script>

<template>
  <Teleport to="body">
    <div ref="dialogRoot" data-testid="bulk-apply-modal" class="fixed inset-0 z-[80] flex items-end sm:items-center justify-center p-0 sm:p-4" role="dialog" aria-modal="true" :aria-label="$t('roles.0249')">
      <div class="absolute inset-0 bg-black/45" @click="emit('close')" />
      <form class="relative w-full sm:max-w-md rounded-t-2xl sm:rounded-2xl bg-white border border-[#EAEAEF] shadow-xl overflow-hidden" @submit.prevent="submit">
        <header class="h-12 px-4 flex items-center justify-between border-b border-[#EAEAEF]">
          <h2 class="text-sm font-semibold text-[#111113]">{{ $t('roles.0248') }}</h2>
          <button type="button" :aria-label="$t('vm.0037')" :title="$t('vm.0037')" class="w-10 h-10 rounded-lg hover:bg-[#F4F4F5] flex items-center justify-center" @click="emit('close')"><X class="w-4 h-4" /></button>
        </header>
        <div class="p-4 space-y-3 text-xs">
          <p v-if="done" role="status" class="p-3 rounded-xl bg-emerald-50 text-emerald-700">{{ done }}</p>
          <template v-else>
            <p class="text-[#52525B]">{{ $t('roles.0250') }}</p>
            <label v-if="eligible.length" class="flex items-center gap-2 min-h-10">
              <input type="checkbox" :checked="allSelected" @change="toggleAll" />
              <span>{{ $t('roles.0251') }}</span><span class="text-[#8A8A93]">{{ $t('roles.0252', { 0: selected.length }) }}</span>
            </label>
            <p v-else class="text-[#8A8A93]">{{ $t('roles.0253') }}</p>
            <div class="max-h-56 overflow-y-auto feishu-scroll space-y-1">
              <label v-for="a in eligible" :key="a.id" class="flex items-center gap-2 min-h-10 px-2 rounded-lg hover:bg-[#F7F7F8]">
                <input type="checkbox" :checked="selected.includes(a.id)" @change="toggle(a.id)" />
                <span class="truncate">{{ a.display_name }} <span class="text-[#8A8A93]">@{{ a.handle }}</span></span>
              </label>
            </div>
            <p class="text-[11px] text-[#8A8A93]">{{ $t('roles.0258') }}</p>
            <p v-if="error" role="alert" class="text-red-600">{{ error }}</p>
          </template>
        </div>
        <footer class="px-4 py-3 border-t border-[#EAEAEF] flex justify-end gap-2">
          <button type="button" class="h-11 sm:h-10 px-4 rounded-xl border border-[#E4E4E8] text-[#52525B]" @click="emit('close')">{{ done ? $t('roles.0259') : $t('agents.0048') }}</button>
          <button v-if="!done" type="submit" :disabled="applying || !selected.length" class="h-11 sm:h-10 px-4 rounded-xl bg-[#18181B] text-white font-medium disabled:opacity-50">{{ applying ? $t('roles.0255') : $t('roles.0254') }}</button>
        </footer>
      </form>
    </div>
  </Teleport>
</template>
