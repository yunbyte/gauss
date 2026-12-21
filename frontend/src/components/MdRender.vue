<script setup lang="ts">
// Markdown 与 LaTeX 的统一渲染组件。OCR 与模型输出全链路约定为
// Markdown 加 $...$ / $$...$$ 公式，这里用 markdown-it 加 KaTeX 一次渲染。
import { computed } from 'vue'
import MarkdownIt from 'markdown-it'
import katex from 'katex'
import 'katex/dist/katex.min.css'

const props = defineProps<{ source: string }>()

const md = new MarkdownIt({ html: false, linkify: false, breaks: true })

function renderMath(latex: string, display: boolean): string {
  try {
    return katex.renderToString(latex, { displayMode: display, throwOnError: false })
  } catch {
    return latex
  }
}

// 先抽走公式再交给 markdown-it，避免下划线等 LaTeX 记号被当成强调语法。
// 除约定的 $...$ / $$...$$ 外兼容 \(...\) 与 \[...\]，模型偶发会用这组定界符。
// 占位符用私用区字符 U+E000，正文里不会出现。
function render(source: string): string {
  const segments: string[] = []
  const stash = (latex: string, display: boolean): string => {
    segments.push(renderMath(latex, display))
    return `\uE000${segments.length - 1}\uE000`
  }
  const withoutMath = source
    .replace(/\$\$([\s\S]+?)\$\$/g, (_, latex: string) => stash(latex, true))
    .replace(/\\\[([\s\S]+?)\\\]/g, (_, latex: string) => stash(latex, true))
    .replace(/\$([^$\n]+?)\$/g, (_, latex: string) => stash(latex, false))
    .replace(/\\\(([\s\S]+?)\\\)/g, (_, latex: string) => stash(latex, false))
  return md.render(withoutMath).replace(/\uE000(\d+)\uE000/g, (_, i: string) => {
    return segments[Number(i)] ?? ''
  })
}

const html = computed(() => render(props.source))
</script>

<template>
  <div class="md-render" v-html="html"></div>
</template>

<style scoped>
.md-render {
  font-size: 0.92rem;
  line-height: 1.7;
  word-break: break-word;
}

.md-render :deep(p) {
  margin: 0.35rem 0;
}

.md-render :deep(.katex-display) {
  margin: 0.5rem 0;
  overflow-x: auto;
}
</style>
