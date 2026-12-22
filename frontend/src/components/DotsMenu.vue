<script setup lang="ts">
// 三点「更多操作」菜单：点击 ⋯ 弹出操作项，点击外部自动收起。
// 防误触：删除类操作不直接暴露为图标按钮，先经此菜单确认入口。
import { onMounted, onUnmounted, ref } from 'vue'

const props = defineProps<{
  itemLabel?: string
  title?: string
}>()

const emit = defineEmits<{ action: [] }>()

const open = ref(false)
const root = ref<HTMLElement | null>(null)

function toggle() {
  open.value = !open.value
}

function run() {
  open.value = false
  emit('action')
}

function onDocClick(event: MouseEvent) {
  if (!root.value?.contains(event.target as Node)) open.value = false
}

onMounted(() => document.addEventListener('click', onDocClick))
onUnmounted(() => document.removeEventListener('click', onDocClick))
</script>

<template>
  <div ref="root" class="dots-menu" @click.stop>
    <button
      type="button"
      class="dots-btn"
      :title="title ?? '更多操作'"
      @click="toggle"
    >
      ⋯
    </button>
    <div v-if="open" class="menu">
      <button type="button" class="menu-item danger" @click="run">
        {{ props.itemLabel ?? '删除' }}
      </button>
    </div>
  </div>
</template>

<style scoped>
.dots-menu {
  position: relative;
  display: inline-flex;
  flex-shrink: 0;
}

.dots-btn {
  border: none;
  background: transparent;
  color: var(--color-text);
  opacity: 0.5;
  border-radius: 6px;
  padding: 0.05rem 0.4rem;
  cursor: pointer;
  font-size: 0.9rem;
  line-height: 1.4;
}

.dots-btn:hover {
  opacity: 1;
  background: rgba(0, 0, 0, 0.06);
}

.menu {
  position: absolute;
  top: 100%;
  right: 0;
  margin-top: 0.2rem;
  background: var(--color-background);
  border: 1px solid var(--color-border);
  border-radius: 8px;
  box-shadow: 0 4px 14px rgba(0, 0, 0, 0.12);
  z-index: 30;
  min-width: 8rem;
  overflow: hidden;
}

.menu-item {
  display: block;
  width: 100%;
  border: none;
  background: transparent;
  color: var(--color-text);
  text-align: left;
  padding: 0.4rem 0.8rem;
  cursor: pointer;
  font-size: 0.85rem;
}

.menu-item:hover {
  background: var(--color-background-mute);
}

.menu-item.danger:hover {
  color: #c0392b;
  background: rgba(192, 57, 43, 0.08);
}
</style>
