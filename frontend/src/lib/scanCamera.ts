/** Negotiate the selected lens before the QR decoder sees its first frame. */
const DISCOVERY_SIZE = 16384;

type Constraints = MediaTrackConstraints & { resizeMode?: ConstrainDOMString };
type CameraCaps = MediaTrackCapabilities & { resizeMode?: string[]; focusMode?: string[] };
type Size = { width: number; height: number };
type Box = { minW: number; maxW: number; minH: number; maxH: number };

function capsOf(track: MediaStreamTrack): Partial<CameraCaps> {
  try { return track.getCapabilities?.() ?? {}; } catch { return {}; }
}

function modeUnavailable(error: unknown) {
  return error instanceof DOMException && ["OverconstrainedError", "NotFoundError"].includes(error.name);
}

export async function openScanCamera(video: HTMLVideoElement, deviceId: string, signal: AbortSignal) {
  if (!navigator.mediaDevices?.getUserMedia) throw new Error("此浏览器无法打开摄像头，请使用 HTTPS 访问");
  let stream: MediaStream | null = null;
  const checkActive = () => { if (signal.aborted) throw new DOMException("Stopped camera", "AbortError"); };
  const stop = () => {
    if (stream && video.srcObject === stream) video.srcObject = null;
    stream?.getTracks().forEach(track => track.stop());
    stream = null;
  };
  signal.addEventListener("abort", stop, { once: true });
  let source: Constraints = deviceId ? {deviceId:{exact:deviceId}} : {facingMode:{exact:"environment"}};

  async function acquire(mode: Constraints) {
    checkActive();
    // Mobile cameras may need to release the previous hardware mode before changing resolution.
    stop();
    const next = await navigator.mediaDevices.getUserMedia({audio:false, video:{...source, ...mode}});
    if (signal.aborted) {
      next.getTracks().forEach(track => track.stop());
      checkActive();
    }
    stream = next;
    video.srcObject = next;
    await video.play();
    checkActive();
    if (!video.videoWidth || !video.videoHeight) throw new Error("摄像头未返回视频画面");
    return {width:video.videoWidth, height:video.videoHeight};
  }

  const continuousFocus = {focusMode:"continuous"} as MediaTrackConstraintSet;
  const initial: Constraints = {width:{ideal:DISCOVERY_SIZE}, height:{ideal:DISCOVERY_SIZE},
    resizeMode:{ideal:"none"}, advanced:[continuousFocus]};
  try {
    let actual: Size;
    try { actual = await acquire(initial); }
    catch (error) {
      if (!modeUnavailable(error)) throw error;
      if (!deviceId) source = {facingMode:{ideal:"environment"}};
      try { actual = await acquire(initial); }
      catch (retryError) {
        if (!modeUnavailable(retryError)) throw retryError;
        actual = await acquire({});
      }
    }
    const track = (video.srcObject as MediaStream).getVideoTracks()[0];
    const selectedId = track.getSettings().deviceId || deviceId;
    if (selectedId) source = {deviceId:{exact:selectedId}};
    const caps = capsOf(track);
    const native: Constraints = caps.resizeMode?.includes("none") ? {resizeMode:{exact:"none"}} : {};
    if (caps.focusMode?.includes("continuous")) native.advanced = [continuousFocus];
    const maxW = caps.width?.max || Math.max(DISCOVERY_SIZE, actual.width);
    const maxH = caps.height?.max || Math.max(DISCOVERY_SIZE, actual.height);
    // Capabilities expose independent axis ranges; the maximum width and maximum
    // height need not coexist. Compare areas of real frames, allowing rotation.
    const orient = (size: Size, box: Box) => {
      for (const s of [size, {width:size.height, height:size.width}]) {
        if (s.width >= box.minW && s.width <= box.maxW && s.height >= box.minH && s.height <= box.maxH) return s;
      }
      return undefined;
    };
    let best = {...actual};
    let bestArea = best.width * best.height;
    let live = true;
    async function probe(mode: Constraints, box: Box) {
      live = false;
      try {
        actual = await acquire({...native, ...mode});
        live = true;
        const observed = orient(actual, box);
        if (actual.width * actual.height > bestArea) {
          best = observed ?? orient(actual, bounds) ?? actual;
          bestArea = best.width * best.height;
        }
        return observed;
      } catch (error) {
        if (!modeUnavailable(error) && !(error instanceof DOMException && error.name === "NotReadableError")) throw error;
        return undefined;
      }
    }
    const bounds = {minW:1,maxW,minH:1,maxH};
    best = orient(best,bounds) ?? best;
    if (bestArea < maxW * maxH) {
      await probe({width:{exact:maxW}, height:{exact:maxH}}, {minW:maxW,maxW,minH:maxH,maxH});
      const boxes = [bounds];
      // Probe native modes that could still beat the best delivered frame.
      // Keep negotiation bounded on devices exposing synthesized pixel-by-pixel modes.
      const maxProbes = native.resizeMode && caps.width?.max && caps.height?.max ? Infinity : 10;
      for (let attempts=0; boxes.length && attempts<maxProbes; attempts++) {
        const box = boxes.pop()!;
        box.minW = Math.max(box.minW, Math.floor(bestArea / box.maxH) + 1);
        box.minH = Math.max(box.minH, Math.floor(bestArea / box.maxW) + 1);
        if (box.minW > box.maxW || box.minH > box.maxH) continue;
        const s = await probe({
          width:{min:box.minW,max:box.maxW,ideal:box.maxW},
          height:{min:box.minH,max:box.maxH,ideal:box.maxH},
        }, box);
        if (s) {
          boxes.push({...box, minW:s.width+1});
          boxes.push({...box, maxW:s.width, minH:s.height+1});
        }
      }
    }
    // Some mobile browsers expose no ranges and ignore ideal or range requests,
    // while still honoring explicit video modes on the same lens.
    if (!caps.width?.max || !caps.height?.max) {
      const commonModes = [[7680, 4320], [4096, 3072], [4032, 3024], [4096, 2160], [3840, 2160],
        [3264, 2448], [2560, 1920], [2560, 1440], [2048, 1536], [1920, 1080], [1600, 1200], [1280, 960],
        [1280, 720], [1024, 768], [800, 600], [640, 480]];
      for (const [width, height] of commonModes) {
        if (width * height <= bestArea) break;
        if (width <= maxW && height <= maxH) {
          await probe({width:{exact:width}, height:{exact:height}}, {minW:width,maxW:width,minH:height,maxH:height});
        }
      }
    }
    if (!live || actual.width * actual.height < bestArea) {
      try { actual = await acquire({...native,width:{exact:best.width},height:{exact:best.height}}); }
      catch (error) {
        if (!modeUnavailable(error)) throw error;
        actual = await acquire({width:{ideal:best.width},height:{ideal:best.height}});
      }
    }
    const finalTrack = (video.srcObject as MediaStream).getVideoTracks()[0];
    checkActive();
    return {deviceId:finalTrack.getSettings().deviceId || selectedId, width:video.videoWidth, height:video.videoHeight};
  } catch (error) {
    stop();
    throw error;
  }
}
