// Камера: BarcodeDetector, запасной ZXing (iPhone), пауза от повторов.
import { el, iconButton } from './ui.js';
import { t } from './i18n.js';

const FORMATS = ['ean_13', 'ean_8', 'upc_a', 'upc_e', 'code_128'];

async function makeDetector() {
  if ('BarcodeDetector' in window) {
    try {
      const supported = await window.BarcodeDetector.getSupportedFormats();
      const formats = FORMATS.filter((f) => supported.includes(f));
      if (formats.length) {
        const native = new window.BarcodeDetector({ formats });
        return async (video) => {
          const found = await native.detect(video);
          return found.length ? found[0].rawValue : null;
        };
      }
    } catch { /* падаем на ZXing */ }
  }
  const Z = window.ZXing;
  if (!Z) throw new Error('no detector');
  const hints = new Map();
  hints.set(Z.DecodeHintType.POSSIBLE_FORMATS, [Z.BarcodeFormat.EAN_13, Z.BarcodeFormat.EAN_8,
    Z.BarcodeFormat.UPC_A, Z.BarcodeFormat.UPC_E, Z.BarcodeFormat.CODE_128]);
  hints.set(Z.DecodeHintType.TRY_HARDER, true);
  const reader = new Z.MultiFormatReader();
  reader.setHints(hints);
  const canvas = document.createElement('canvas');
  const ctx = canvas.getContext('2d', { willReadFrequently: true });
  return async (video) => {
    if (!video.videoWidth) return null;
    canvas.width = video.videoWidth;
    canvas.height = video.videoHeight;
    ctx.drawImage(video, 0, 0);
    try {
      const source = new Z.HTMLCanvasElementLuminanceSource(canvas);
      return reader.decode(new Z.BinaryBitmap(new Z.HybridBinarizer(source))).getText();
    } catch { return null; }
  };
}

let active = null; // одна камера на всё приложение
let cameraWanted = true;
let lastCode = null;
let lastTime = 0;
let hold = false;

// После формы нового товара упаковка ещё перед камерой: первое чтение того же кода не считаем новым сканом
export function holdLastCode() { hold = true; }

export function stopScanner() {
  if (!active) return;
  active.stopped = true;
  clearInterval(active.timer);
  if (active.stream) active.stream.getTracks().forEach((track) => track.stop());
  active = null;
}

export function scanner(onCode) {
  const video = el('video', { playsinline: true, muted: true, autoplay: true });
  video.muted = true;
  const off = iconButton('camera_off', t('camera_off'), () => flip(), 'cam-off');
  const view = el('div', { class: 'view', hidden: true }, video, el('div', { class: 'frame' }, el('i'), el('i')), off);
  const note = el('p', { class: 'hint', hidden: true, text: t('camera_fail') });
  const toggle = iconButton('camera', t('camera_on'), () => flip(), 'cam-on', true);
  function flip() {
    cameraWanted = !active;
    if (active) { stopScanner(); paint(); } else start();
  }
  function paint() {
    view.hidden = !active;
    toggle.hidden = Boolean(active);
  }

  async function start() {
    stopScanner();
    const session = { stopped: false, timer: null, stream: null };
    active = session;
    note.hidden = true;
    paint();
    try {
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: { ideal: 'environment' }, width: { ideal: 1280 }, height: { ideal: 720 } },
        audio: false,
      });
      if (session.stopped) { stream.getTracks().forEach((track) => track.stop()); return; }
      session.stream = stream;
      video.srcObject = stream;
      await video.play();
      const detect = await makeDetector();
      if (session.stopped) return;
      let busy = false;
      const started = Date.now();
      session.timer = setInterval(async () => {
        if (busy || document.querySelector('.modal')) return;
        if (!video.isConnected) { stopScanner(); return; }
        busy = true;
        try {
          const code = await detect(video);
          if (code && !session.stopped) {
            const now = Date.now();
            // пока код в кадре, окно продлевается: одна упаковка не добавится дважды
            const held = hold && now - started < 4000;
            hold = false;
            const repeat = code === lastCode && (held || now - lastTime < 1500);
            lastCode = code;
            lastTime = now;
            if (!repeat) onCode(code);
          }
        } catch { /* кадр не прочитан */ }
        busy = false;
      }, 200);
    } catch {
      if (active === session) stopScanner();
      paint();
      note.hidden = false;
    }
  }

  paint();
  return {
    node: el('div', { class: 'scanner' }, view, note, toggle),
    autostart() { if (cameraWanted) start(); },
  };
}

window.addEventListener('pagehide', stopScanner);
