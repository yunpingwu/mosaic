<script setup lang="ts">
import { nextTick, onBeforeUnmount, onMounted, ref } from 'vue'
import { AnnotationMode, getDocument, GlobalWorkerOptions, type PDFDocumentProxy } from 'pdfjs-dist'
import workerUrl from 'pdfjs-dist/build/pdf.worker.min.mjs?url'
import { EventBus, PDFSinglePageViewer, PDFViewer } from 'pdfjs-dist/web/pdf_viewer.mjs'
import 'pdfjs-dist/web/pdf_viewer.css'

GlobalWorkerOptions.workerSrc = workerUrl
const props = defineProps<{ src: string; slides: boolean }>()
const root = ref<HTMLDivElement>()
const viewport = ref<HTMLDivElement>()
const strip = ref<HTMLElement>()
const page = ref(1)
const count = ref(0)
const scale = ref(100)
const error = ref('')
const full = ref(false)
const showStrip = ref(window.innerWidth > 720)
const supportsFullscreen = ref(document.fullscreenEnabled)
const fit = props.slides ? 'page-fit' : 'page-width'
const controller = new AbortController()
let viewer: PDFViewer
let task: ReturnType<typeof getDocument> | undefined
let pdf: PDFDocumentProxy
let resize: ResizeObserver

function go(n: number) {
  if (Number.isInteger(n) && count.value) viewer.currentPageNumber = Math.min(count.value, Math.max(1, n))
}
function jump(event: Event) {
  const input = event.target as HTMLInputElement
  if (input.value) go(input.valueAsNumber)
  input.value = String(page.value)
}
function keydown(event: KeyboardEvent) {
  if (event.target instanceof HTMLInputElement || event.altKey || event.ctrlKey || event.metaKey) return
  if (!props.slides || !['ArrowLeft', 'ArrowRight', 'PageUp', 'PageDown'].includes(event.key)) return
  event.preventDefault()
  go(page.value + (['ArrowLeft', 'PageUp'].includes(event.key) ? -1 : 1))
}
function toggleFullscreen() {
  const change = full.value ? document.exitFullscreen() : root.value?.requestFullscreen()
  change?.catch(() => { supportsFullscreen.value = false })
}
function fitPage() {
  viewer.currentScaleValue = fit
}
function followPage() {
  if (!showStrip.value) return
  strip.value?.children[page.value - 1]?.scrollIntoView({ block: 'nearest' })
}

// 只给可见及相邻缩略图分配像素，快速滚动或关闭时取消未完成的绘制。
const thumbs = new Map<HTMLCanvasElement, AbortController>()
const observer = new IntersectionObserver(entries => {
  for (const entry of entries) {
    const canvas = entry.target as HTMLCanvasElement
    if (entry.isIntersecting) {
      const job = new AbortController()
      thumbs.set(canvas, job)
      void drawThumb(canvas, job.signal)
    } else {
      thumbs.get(canvas)?.abort()
      thumbs.delete(canvas)
      canvas.width = 0
    }
  }
}, { rootMargin: '180px' })

async function drawThumb(canvas: HTMLCanvasElement, signal: AbortSignal) {
  try {
    const item = await pdf.getPage(Number(canvas.dataset.page))
    if (signal.aborted) return
    const base = item.getViewport({ scale: 1 })
    const view = item.getViewport({ scale: Math.min(180 / base.width, 260 / base.height) })
    canvas.width = Math.ceil(view.width)
    canvas.height = Math.ceil(view.height)
    const render = item.render({ canvas, viewport: view, annotationMode: AnnotationMode.DISABLE })
    signal.addEventListener('abort', () => render.cancel(), { once: true })
    await render.promise
  } catch {
    // 缩略图不可用时仍可通过页码导航。
  }
}
onMounted(async () => {
  const container = viewport.value!
  const eventBus = new EventBus()
  const options = {
    container,
    eventBus,
    abortSignal: controller.signal,
    annotationMode: AnnotationMode.DISABLE,
    removePageBorders: true,
  }
  const base = new URL(import.meta.env.BASE_URL + 'pdfjs/', location.href).href
  try {
    viewer = props.slides ? new PDFSinglePageViewer(options) : new PDFViewer(options)
    eventBus.on('pagesinit', async () => {
      if (controller.signal.aborted) return
      count.value = pdf.numPages
      fitPage()
      await nextTick()
      strip.value?.querySelectorAll('canvas').forEach(canvas => observer.observe(canvas))
    })
    eventBus.on('pagechanging', () => {
      page.value = viewer.currentPageNumber
      followPage()
    })
    eventBus.on('scalechanging', () => { scale.value = Math.round(viewer.currentScale * 100) })
    eventBus.on('pagerendered', ({ error: cause }: { error?: unknown }) => {
      if (cause) error.value = '页面渲染失败，请在新窗口查看或下载原文件。'
    })
    resize = new ResizeObserver(() => {
      if (count.value && viewer.currentScaleValue === fit) fitPage()
    })
    resize.observe(container)
    document.addEventListener('fullscreenchange', () => {
      full.value = document.fullscreenElement === root.value
      fitPage()
    }, { signal: controller.signal })
    root.value?.focus({ preventScroll: true })
    task = getDocument({
      url: props.src,
      withCredentials: true,
      cMapUrl: base + 'cmaps/', standardFontDataUrl: base + 'standard_fonts/',
      wasmUrl: base + 'wasm/', iccUrl: base + 'iccs/',
    })
    task.onPassword = () => {
      error.value = '文件已加密，请下载原文件后打开。'
      void task?.destroy()
    }
    pdf = await task.promise
    if (!controller.signal.aborted) viewer.setDocument(pdf)
  } catch {
    error.value ||= '无法加载预览，请在新窗口查看或下载原文件。'
  }
})
onBeforeUnmount(() => {
  observer.disconnect()
  thumbs.forEach(job => job.abort())
  resize?.disconnect()
  viewer?.setDocument(null)
  controller.abort()
  void task?.destroy()
})
</script>

<template>
  <div ref="root" class="reader" :class="{ slides }" tabindex="-1" @keydown="keydown">
    <div v-if="count" class="controls">
      <button :aria-pressed="showStrip" @click="showStrip = !showStrip; nextTick(followPage)">缩略图</button>
      <div>
        <button aria-label="上一页" :disabled="page === 1" @click="go(page - 1)">‹</button>
        <input aria-label="页码" type="number" min="1" :max="count" :value="page" @change="jump" @keydown.enter="($event.target as HTMLInputElement).blur()" />
        / {{ count }}
        <button aria-label="下一页" :disabled="page === count" @click="go(page + 1)">›</button>
      </div>
      <div>
        <button aria-label="缩小" :disabled="scale <= 10" @click="viewer.decreaseScale()">−</button>
        <output>{{ scale }}%</output>
        <button aria-label="放大" :disabled="scale >= 1000" @click="viewer.increaseScale()">+</button>
        <button @click="fitPage">{{ slides ? '适应页面' : '适应宽度' }}</button>
      </div>
      <button v-if="supportsFullscreen" @click="toggleFullscreen">{{ full ? '退出全屏' : '全屏' }}</button>
    </div>
    <div class="workspace">
      <nav v-show="showStrip && count" ref="strip" aria-label="页面缩略图">
        <button v-for="n in count" :key="n" :aria-current="n === page ? 'page' : undefined" :aria-label="'第 ' + n + ' 页'" @click="go(n)">
          <canvas :data-page="n" width="0" height="0"></canvas>{{ n }}
        </button>
      </nav>
      <div class="stage">
        <div ref="viewport" class="viewport" tabindex="0">
          <div class="pdfViewer"></div>
        </div>
        <p v-if="error || !count" role="status">{{ error || '正在加载页面…' }}</p>
      </div>
    </div>
  </div>
</template>

<style scoped>
.reader, .workspace, .controls, .controls div { display: flex; align-items: center; }
.reader, .workspace, .stage { flex: 1; min-height: 0; min-width: 0; align-items: stretch; }
.reader { flex-direction: column; outline: none; background: var(--paper); color: var(--ink-2); font-size: 13px; }
.controls { padding: 7px 12px; gap: 6px; flex-wrap: wrap; justify-content: space-between; border-bottom: 1px solid var(--line); background: var(--surface); }
.controls div { gap: 4px; font-variant-numeric: tabular-nums; }
button, input { background: transparent; color: inherit; font: inherit; border: 1px solid transparent; border-radius: 6px; padding: 5px 7px; }
button[aria-label] { font-size: 20px; line-height: 18px; min-width: 30px; }
button:disabled { opacity: .35; }
button:hover:not(:disabled), button[aria-pressed=true], button[aria-current] { background: var(--accent-soft); color: var(--accent); }
input { width: 4.5em; text-align: center; border-color: var(--line); appearance: textfield; }
input::-webkit-inner-spin-button { appearance: none; }
output { width: 4em; text-align: center; }
nav { width: 114px; flex: none; padding: 8px; overflow: auto; scrollbar-width: thin; border-right: 1px solid var(--line); background: var(--surface); }
nav button[aria-label] { width: 100%; font-size: 12px; margin-bottom: 5px; }
nav button[aria-current] { border-color: var(--accent); }
canvas { display: block; width: 100%; aspect-ratio: 3/4; object-fit: contain; margin-bottom: 4px; }
.slides canvas { aspect-ratio: 16/9; }
.stage { position: relative; background: #e7eaef; }
.viewport { position: absolute; inset: 12px; overflow: auto; overscroll-behavior: contain; }
.pdfViewer { --pdfViewer-padding-bottom: 0; }
.pdfViewer :deep(.page) { box-shadow: 0 1px 5px #18244026; margin: 0 auto 12px; }
.slides .pdfViewer { display: grid; min-height: 100%; align-items: center; }
.slides .pdfViewer :deep(.page) { margin-bottom: 0; }
p { position: absolute; inset: 0; display: grid; place-items: center; background: var(--paper); }
@media (max-width: 600px) {
  nav { width: 76px; padding: 4px; }
  .controls { justify-content: center; padding: 5px; gap: 2px; }
}
</style>
