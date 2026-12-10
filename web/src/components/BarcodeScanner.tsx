'use client';

/**
 * 相机扫码弹层(首页搜索框左侧扫描键)。
 * 优先用浏览器原生 BarcodeDetector 识别条码/称重标签码;
 * 不支持相机或识别的浏览器(部分 iOS Safari)回落手动输入条码号。
 * 扫到/输完的码交给 onDetect,由调用方决定去向。
 */
import { useEffect, useRef, useState } from 'react';

interface DetectedBarcode {
  rawValue: string;
}
interface BarcodeDetectorLike {
  detect: (source: CanvasImageSource) => Promise<DetectedBarcode[]>;
}
type BarcodeDetectorCtor = new (options?: { formats?: string[] }) => BarcodeDetectorLike;

function getBarcodeDetector(): BarcodeDetectorCtor | null {
  if (typeof window === 'undefined') return null;
  const ctor = (window as unknown as { BarcodeDetector?: BarcodeDetectorCtor }).BarcodeDetector;
  return ctor ?? null;
}

export default function BarcodeScanner({
  open,
  onClose,
  onDetect,
}: {
  open: boolean;
  onClose: () => void;
  onDetect: (code: string) => void;
}) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const [manual, setManual] = useState('');
  const [cameraState, setCameraState] = useState<'idle' | 'on' | 'denied'>('idle');
  // 挂载即判定支持度(父组件条件挂载,每次打开都是新实例)
  const [supported] = useState(
    () =>
      !!getBarcodeDetector() &&
      typeof navigator !== 'undefined' &&
      !!navigator.mediaDevices?.getUserMedia,
  );

  useEffect(() => {
    if (!open || !supported) return;
    const Detector = getBarcodeDetector();
    if (!Detector) return;
    let stream: MediaStream | null = null;
    let raf = 0;
    let stopped = false;
    const detector = new Detector({
      formats: ['ean_13', 'ean_8', 'upc_a', 'upc_e', 'code_128', 'code_39', 'itf'],
    });

    navigator.mediaDevices
      .getUserMedia({ video: { facingMode: 'environment' }, audio: false })
      .then((s) => {
        if (stopped) {
          s.getTracks().forEach((t) => t.stop());
          return;
        }
        stream = s;
        setCameraState('on');
        const video = videoRef.current;
        if (video) {
          video.srcObject = s;
          void video.play().catch(() => {});
        }
        const tick = async () => {
          if (stopped || !videoRef.current) return;
          try {
            const found = await detector.detect(videoRef.current);
            const code = found[0]?.rawValue?.trim();
            if (code) {
              onDetect(code);
              return;
            }
          } catch {
            // 单帧识别失败忽略,继续下一帧
          }
          raf = requestAnimationFrame(() => void tick());
        };
        raf = requestAnimationFrame(() => void tick());
      })
      .catch(() => {
        if (!stopped) setCameraState('denied');
      });

    return () => {
      stopped = true;
      cancelAnimationFrame(raf);
      stream?.getTracks().forEach((t) => t.stop());
    };
  }, [open, supported, onDetect]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-end justify-center bg-black/60 sm:items-center" role="dialog" aria-modal="true" aria-label="扫码">
      <div className="w-full max-w-md rounded-t-3xl bg-white p-4 pb-6 shadow-xl sm:rounded-3xl">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="text-base font-bold text-gray-800">扫商品条码 / 称重标签</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="关闭扫码"
            className="rounded-full bg-gray-100 px-3 py-1 text-sm font-bold text-gray-600 active:scale-95"
          >
            关闭
          </button>
        </div>

        <div className="relative aspect-[4/3] overflow-hidden rounded-2xl bg-gray-900">
          <video ref={videoRef} playsInline muted className="h-full w-full object-cover" />
          <div className="pointer-events-none absolute inset-x-10 top-1/2 h-24 -translate-y-1/2 rounded-xl border-2 border-emerald-400/90" />
          {!supported && (
            <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-sm text-white/90">
              当前浏览器不支持相机扫码,请在下方输入条码号
            </p>
          )}
          {cameraState === 'denied' && (
            <p className="absolute inset-0 flex items-center justify-center px-6 text-center text-sm text-white/90">
              相机未开启,请允许相机权限,或在下方输入条码号
            </p>
          )}
          {supported && cameraState === 'idle' && (
            <p className="absolute inset-0 flex items-center justify-center text-sm text-white/90">
              正在打开相机…
            </p>
          )}
        </div>

        <div className="mt-3 flex gap-2">
          <input
            value={manual}
            onChange={(e) => setManual(e.target.value.trim())}
            onKeyDown={(e) => {
              if (e.key === 'Enter' && manual.length >= 8) onDetect(manual);
            }}
            placeholder="或输入条码号"
            inputMode="numeric"
            className="min-w-0 flex-1 rounded-full border border-gray-200 px-4 py-2.5 text-[15px] outline-none focus:border-emerald-500"
          />
          <button
            type="button"
            disabled={manual.length < 8}
            onClick={() => onDetect(manual)}
            className="shrink-0 rounded-full bg-emerald-600 px-5 py-2.5 text-sm font-bold text-white active:scale-95 disabled:opacity-40"
          >
            确定
          </button>
        </div>
      </div>
    </div>
  );
}
