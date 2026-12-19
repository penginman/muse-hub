<script setup lang="ts">
import { ref } from 'vue'
import { Upload } from 'lucide-vue-next'
import { ApiError } from '@/api/client'
import { rolePresetApi } from '@/api/role-presets'
import { t as i18nText } from '@/i18n'
import type { RolePresetOut } from '@/types/roles'

const emit = defineEmits<{
  (e: 'imported', preset: RolePresetOut): void
  (e: 'toast', payload: { text: string; tone: 'info' | 'success' | 'error' }): void
}>()
const fileInput = ref<HTMLInputElement | null>(null)
const importing = ref(false)

async function onFile(event: Event) {
  const target = event.target as HTMLInputElement
  const file = target.files?.[0]
  target.value = ''
  if (!file) return
  if (!/\.(role\.)?md$/i.test(file.name)) {
    emit('toast', { text: i18nText('roles.0247'), tone: 'error' })
    return
  }
  importing.value = true
  try {
    emit('imported', await rolePresetApi.importMd(await file.text()))
  } catch (err) {
    const reason = err instanceof ApiError ? err.message : i18nText('roles.0244', { 0: '' })
    emit('toast', { text: i18nText('roles.0244', { 0: reason }), tone: 'error' })
  } finally {
    importing.value = false
  }
}
</script>

<template>
  <span>
    <button type="button" :aria-label="$t('roles.0243')" :disabled="importing" class="h-10 sm:h-8 px-2.5 sm:px-3 rounded-xl border border-[#E4E4E8] bg-white text-[#52525B] hover:text-[#111113] text-xs inline-flex items-center gap-1 whitespace-nowrap pressable disabled:opacity-50" @click="fileInput?.click()">
      <Upload class="w-4 h-4 sm:w-3.5 sm:h-3.5" /><span class="hidden sm:inline">{{ importing ? $t('roles.0246') : $t('roles.0243') }}</span>
    </button>
    <input ref="fileInput" class="hidden" type="file" accept=".md,text/markdown" @change="onFile" />
  </span>
</template>
