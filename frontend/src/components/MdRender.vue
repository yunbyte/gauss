<script setup lang="ts">
// Markdown 与 LaTeX 的统一渲染组件。OCR 与模型输出全链路约定为
// Markdown 加 $...$ / $$...$$ 公式，这里用 markdown-it 加 KaTeX 一次渲染。
// 解答里的 gauss-figure 代码块（后端核对过的图形数据）画成内联 SVG；
// 渲染失败或流式期间的半截块按约定整块隐掉（宁缺毋滥）。
import { computed } from 'vue'
import MarkdownIt from 'markdown-it'
import katex from 'katex'
import { renderFigure } from '@/utils/figures'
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
  const html = md.render(withoutMath).replace(/\uE000(\d+)\uE000/g, (_, i: string) => {
    return segments[Number(i)] ?? ''
  })
  return replaceFigureBlocks(html)
}

// markdown-it 把 ```gauss-figure 渲染成 pre>code；取出转义后的 JSON
// 画成 SVG。画不出来（半截块/异常数据）整块删掉，不留裸 JSON。
const FIGURE_BLOCK_RE = /<pre><code class="language-gauss-figure">([\s\S]*?)<\/code><\/pre>/g

function unescapeHtml(text: string): string {
  return text
    .replace(/&lt;/g, '<')
    .replace(/&gt;/g, '>')
    .replace(/&quot;/g, '"')
    .replace(/&#39;/g, "'")
    .replace(/&amp;/g, '&')
}

function replaceFigureBlocks(html: string): string {
  return html.replace(FIGURE_BLOCK_RE, (_, body: string) => {
    const svg = renderFigure(unescapeHtml(body).trim())
    return svg ? `<div class="figure-block">${svg}</div>` : ''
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

.md-render :deep(.figure-block) {
  margin: 0.5rem 0;
  border: 1px solid var(--color-border, rgba(128, 128, 128, 0.25));
  border-radius: 10px;
  padding: 0.4rem 0.5rem;
  background: rgba(128, 128, 128, 0.04);
}

.md-render :deep(.figure-block svg) {
  display: block;
  width: 100%;
  max-width: 440px;
  height: auto;
}
</style>
