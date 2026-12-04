import QrScanner from "qr-scanner";

// Limit decoder memory for multi-megapixel photos. Try the whole frame first,
// then overlapping original-size regions for small codes away from the centre.
const tileSize = 1600;
const stride = 1200;

function* regions(width: number, height: number): Generator<QrScanner.ScanRegion> {
  const scale = Math.min(1, tileSize / Math.max(width, height));
  yield {width, height, downScaledWidth: Math.max(1, Math.round(width * scale)),
    downScaledHeight: Math.max(1, Math.round(height * scale))};
  if (scale === 1) return;
  const w = Math.min(width, tileSize);
  const h = Math.min(height, tileSize);
  for (let y = 0; ; y = Math.min(y + stride, height - h)) {
    for (let x = 0; ; x = Math.min(x + stride, width - w)) {
      yield {x, y, width: w, height: h};
      if (x + w === width) break;
    }
    if (y + h === height) break;
  }
}

export async function scanPhoto(file: File, signal: AbortSignal): Promise<string> {
  const image = new Image();
  const url = URL.createObjectURL(file);
  let engine: Awaited<ReturnType<typeof QrScanner.createQrEngine>> | undefined;
  try {
    await new Promise<void>((resolve, reject) => {
      image.onload = () => resolve();
      image.onerror = () => reject(new Error("无法读取照片，请使用 JPEG 或 PNG 格式重拍"));
      image.src = url;
    });
    if (signal.aborted) throw new DOMException("Cancelled", "AbortError");
    engine = await QrScanner.createQrEngine();
    const canvas = document.createElement("canvas");
    for (const scanRegion of regions(image.naturalWidth, image.naturalHeight)) {
      if (signal.aborted) throw new DOMException("Cancelled", "AbortError");
      try {
        const result = await QrScanner.scanImage(image, {qrEngine: engine, canvas, scanRegion, returnDetailedScanResult: true});
        return result.data;
      } catch (error) {
        if (error !== QrScanner.NO_QR_CODE_FOUND) throw error;
      }
    }
    throw new Error("照片中未识别到二维码。请靠近一些，保留完整白边后重拍");
  } finally {
    if (engine instanceof Worker) engine.terminate();
    URL.revokeObjectURL(url);
  }
}
