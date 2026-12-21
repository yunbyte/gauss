// 上传前的图片整理：按 EXIF 摆正方向并压缩到长边 1600 像素的 JPEG。
// createImageBitmap 解码默认遵循 EXIF 方向，重绘画布即完成摆正。

export interface PreparedImage {
  blob: Blob
  url: string
}

export async function prepareImage(file: File | Blob): Promise<PreparedImage> {
  const bitmap = await createImageBitmap(file)
  const maxSide = 1600
  const scale = Math.min(1, maxSide / Math.max(bitmap.width, bitmap.height))
  const width = Math.round(bitmap.width * scale)
  const height = Math.round(bitmap.height * scale)
  const canvas = document.createElement('canvas')
  canvas.width = width
  canvas.height = height
  canvas.getContext('2d')!.drawImage(bitmap, 0, 0, width, height)
  bitmap.close()
  const blob = await new Promise<Blob>((resolve, reject) =>
    canvas.toBlob((b) => (b ? resolve(b) : reject(new Error('图片压缩失败'))), 'image/jpeg', 0.85),
  )
  return { blob, url: URL.createObjectURL(blob) }
}
