/** Cross-browser MediaRecorder + SpeechSynthesis helpers (zero dependencies). */

export const MAX_RECORDING_SECONDS = 30;
export const MIN_AUDIO_BYTES = 1024; // 1 KB
export const MAX_AUDIO_BYTES = 3 * 1024 * 1024; // 3 MB
export const MIC_ENDED_ERROR_MESSAGE =
  "Microphone was disconnected or stopped by your browser. Recording ended — reconnect your mic or type your message.";
export const RECORDING_FAILED_ERROR_MESSAGE =
  "Audio recording failed. Please try again or type your message.";

export interface MediaTrackLike {
  onended: ((this: MediaStreamTrack, ev: Event) => unknown) | null;
  stop: () => void;
}

export interface MediaStreamLike {
  getTracks: () => MediaTrackLike[];
}

export interface RecorderLike {
  readonly state: string;
  readonly mimeType: string;
  ondataavailable: ((event: { data?: Blob }) => void) | null;
  onerror: ((event?: unknown) => void) | null;
  onstop: ((event?: unknown) => void) | null;
  start: () => void;
  stop: () => void;
}

export interface MicRecorderControllerOptions {
  isSupported?: () => boolean;
  pickMimeType?: () => string;
  getUserMedia?: () => Promise<MediaStreamLike>;
  createRecorder?: (stream: MediaStreamLike, mimeType: string) => RecorderLike;
  setIntervalFn?: (fn: () => void, ms: number) => ReturnType<typeof setInterval>;
  clearIntervalFn?: (id: ReturnType<typeof setInterval>) => void;
  nowFn?: () => number;
  maxDurationSeconds?: number;
  onRecordingChange: (recording: boolean) => void;
  onSecondsChange: (seconds: number) => void;
  onError: (message: string | null) => void;
  onRecorded: (chunks: Blob[], mimeType: string) => void;
}

export interface MicRecorderController {
  start: () => Promise<void>;
  stop: (options?: { cancel?: boolean }) => void;
  toggle: () => Promise<void>;
  dispose: () => void;
  readonly isStarting: boolean;
  readonly isRecording: boolean;
}

/** Detach track.onended first so deliberate cleanup never triggers disconnect handling. */
export function stopMediaStream(stream: MediaStreamLike | null): void {
  if (!stream) return;
  for (const track of stream.getTracks()) {
    try {
      track.onended = null;
    } catch {
      // ignore read-only track errors
    }
    try {
      track.stop();
    } catch {
      // ignore track cleanup errors
    }
  }
}

/**
 * Manages microphone acquisition, MediaRecorder lifecycle, track.onended recovery,
 * and strict single-flight locking around asynchronous getUserMedia().
 */
export function createMicRecorderController(
  options: MicRecorderControllerOptions
): MicRecorderController {
  const isSupported = options.isSupported ?? isMediaRecorderSupported;
  const pickMimeType = options.pickMimeType ?? pickSupportedAudioMimeType;
  const getUserMedia =
    options.getUserMedia ??
    (() => navigator.mediaDevices.getUserMedia({ audio: true }) as unknown as Promise<MediaStreamLike>);
  const createRecorder =
    options.createRecorder ??
    ((stream, mimeType) => {
      const nativeStream = stream as unknown as MediaStream;
      const rec = mimeType
        ? new MediaRecorder(nativeStream, { mimeType })
        : new MediaRecorder(nativeStream);
      return rec as unknown as RecorderLike;
    });
  const setIntervalFn = options.setIntervalFn ?? ((fn, ms) => globalThis.setInterval(fn, ms));
  const clearIntervalFn = options.clearIntervalFn ?? ((id) => globalThis.clearInterval(id));
  const nowFn = options.nowFn ?? Date.now;
  const maxDurationSeconds = options.maxDurationSeconds ?? MAX_RECORDING_SECONDS;

  let starting = false;
  let recording = false;
  let disposed = false;
  let pendingCancelled = false;
  let cancelled = false;
  let finalized = false;
  let activeStream: MediaStreamLike | null = null;
  let activeRecorder: RecorderLike | null = null;
  let chunks: Blob[] = [];
  let timerId: ReturnType<typeof setInterval> | null = null;

  function clearTimer(): void {
    if (timerId !== null) {
      clearIntervalFn(timerId);
      timerId = null;
    }
  }

  function detachRecorder(rec: RecorderLike | null): void {
    if (!rec) return;
    try {
      rec.ondataavailable = null;
      rec.onerror = null;
      rec.onstop = null;
    } catch {
      // ignore detach errors
    }
  }

  function releaseActiveStream(): void {
    const stream = activeStream;
    activeStream = null;
    stopMediaStream(stream);
  }

  function resetUiState(): void {
    recording = false;
    if (!disposed) {
      options.onRecordingChange(false);
      options.onSecondsChange(0);
    }
  }

  function finalizeWithoutUpload(errorMessage: string | null): void {
    if (finalized) return;
    finalized = true;
    cancelled = true;
    clearTimer();
    const rec = activeRecorder;
    activeRecorder = null;
    detachRecorder(rec);
    if (rec && rec.state !== "inactive") {
      try {
        rec.stop();
      } catch {
        // ignore stop errors during cleanup
      }
    }
    chunks = [];
    releaseActiveStream();
    resetUiState();
    if (!disposed && errorMessage) {
      options.onError(errorMessage);
    }
  }

  function handleTrackEnded(stream: MediaStreamLike): void {
    if (activeStream !== stream || finalized) return;
    finalizeWithoutUpload(MIC_ENDED_ERROR_MESSAGE);
  }

  async function start(): Promise<void> {
    if (disposed || starting || recording) return;
    options.onError(null);

    if (!isSupported()) {
      options.onError("Audio recording is not supported in this browser. Please type your message.");
      return;
    }

    starting = true;
    pendingCancelled = false;
    let stream: MediaStreamLike | null = null;

    try {
      stream = await getUserMedia();
    } catch (err) {
      starting = false;
      const wasCancelled = pendingCancelled;
      pendingCancelled = false;
      if (!disposed && !wasCancelled) {
        options.onError(describeMediaError(err));
      }
      return;
    }

    if (disposed || pendingCancelled) {
      starting = false;
      pendingCancelled = false;
      stopMediaStream(stream);
      return;
    }

    try {
      const preferredMime = pickMimeType();
      const recorder = createRecorder(stream, preferredMime);

      activeStream = stream;
      activeRecorder = recorder;
      chunks = [];
      cancelled = false;
      finalized = false;
      recording = true;

      for (const track of stream.getTracks()) {
        try {
          track.onended = () => handleTrackEnded(stream!);
        } catch {
          // ignore read-only track errors
        }
      }

      recorder.ondataavailable = (event) => {
        if (event?.data && event.data.size > 0) {
          chunks.push(event.data);
        }
      };

      recorder.onerror = () => {
        if (finalized) return;
        finalizeWithoutUpload(RECORDING_FAILED_ERROR_MESSAGE);
      };

      recorder.onstop = () => {
        if (finalized) return;
        finalized = true;
        clearTimer();
        detachRecorder(recorder);

        const rawMime =
          recorder.mimeType || preferredMime || chunks[0]?.type || "audio/webm";
        const recordedChunks = chunks;
        chunks = [];
        activeRecorder = null;
        releaseActiveStream();

        const shouldSkip = cancelled || disposed;
        cancelled = false;
        resetUiState();

        if (!shouldSkip) {
          options.onRecorded(recordedChunks, rawMime);
        }
      };

      options.onSecondsChange(0);
      options.onRecordingChange(true);
      recorder.start();

      const startedAt = nowFn();
      timerId = setIntervalFn(() => {
        if (finalized || disposed) {
          clearTimer();
          return;
        }
        const elapsed = Math.floor((nowFn() - startedAt) / 1000);
        options.onSecondsChange(Math.min(Math.max(elapsed, 0), maxDurationSeconds));
        if (elapsed >= maxDurationSeconds) {
          stop({ cancel: false });
        }
      }, 250);
    } catch (err) {
      finalized = true;
      clearTimer();
      detachRecorder(activeRecorder);
      activeRecorder = null;
      activeStream = null;
      chunks = [];
      stopMediaStream(stream);
      resetUiState();
      if (!disposed) {
        options.onError(describeMediaError(err));
      }
    } finally {
      starting = false;
    }
  }

  function stop(stopOptions?: { cancel?: boolean }): void {
    const cancel = stopOptions?.cancel ?? false;
    if (cancel && starting) {
      pendingCancelled = true;
    }
    clearTimer();

    const rec = activeRecorder;
    if (rec && !finalized) {
      if (cancel) {
        cancelled = true;
      }
      if (rec.state !== "inactive") {
        try {
          rec.stop();
        } catch {
          finalizeWithoutUpload(null);
        }
      } else {
        finalizeWithoutUpload(null);
      }
      return;
    }

    if (activeStream && !finalized) {
      finalizeWithoutUpload(null);
    }
  }

  async function toggle(): Promise<void> {
    if (recording) {
      stop({ cancel: false });
      return;
    }
    await start();
  }

  function dispose(): void {
    disposed = true;
    pendingCancelled = true;
    starting = false;
    finalizeWithoutUpload(null);
  }

  return {
    start,
    stop,
    toggle,
    dispose,
    get isStarting() {
      return starting;
    },
    get isRecording() {
      return recording;
    },
  };
}

const CANDIDATE_AUDIO_MIME_TYPES: readonly string[] = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4",
  "audio/ogg;codecs=opus",
  "audio/ogg",
  "audio/wav",
];

export function isMediaRecorderSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    typeof navigator !== "undefined" &&
    typeof navigator.mediaDevices?.getUserMedia === "function" &&
    typeof window.MediaRecorder === "function"
  );
}

/** Choose the best supported audio MIME type for Chrome, Brave, Edge, Firefox, and Safari. */
export function pickSupportedAudioMimeType(): string {
  if (typeof window === "undefined" || typeof window.MediaRecorder !== "function") {
    return "";
  }
  if (typeof window.MediaRecorder.isTypeSupported !== "function") {
    return "";
  }
  for (const candidate of CANDIDATE_AUDIO_MIME_TYPES) {
    try {
      if (window.MediaRecorder.isTypeSupported(candidate)) {
        return candidate;
      }
    } catch {
      // continue probing fallbacks
    }
  }
  return "";
}

export function formatRecordingTime(seconds: number): string {
  const safe = Math.max(0, Math.floor(seconds));
  const mins = Math.floor(safe / 60);
  const secs = safe % 60;
  return `${mins}:${String(secs).padStart(2, "0")}`;
}

export function describeMediaError(err: unknown): string {
  const name =
    typeof err === "object" && err !== null && "name" in err
      ? String((err as { name?: unknown }).name ?? "")
      : "";
  switch (name) {
    case "NotAllowedError":
    case "PermissionDeniedError":
      return "Microphone permission was denied. Allow microphone access in your browser settings or type your message.";
    case "NotFoundError":
    case "DevicesNotFoundError":
      return "No microphone was detected. Check your audio input or type your message.";
    case "NotReadableError":
    case "TrackStartError":
      return "Your microphone is already in use by another app. Close it and try again, or type your message.";
    case "NotSupportedError":
      return "Audio recording is not supported in this browser. Please type your message instead.";
    case "SecurityError":
      return "Microphone access requires a secure HTTPS connection (or localhost). Please type your message.";
    default:
      return "Could not start audio recording. You can keep typing normally.";
  }
}

export function isSpeechSynthesisSupported(): boolean {
  return (
    typeof window !== "undefined" &&
    "speechSynthesis" in window &&
    typeof window.SpeechSynthesisUtterance === "function"
  );
}

export function stripMarkdownForSpeech(markdown: string): string {
  return markdown
    .replace(/```[\s\S]*?```/g, " ")
    .replace(/`([^`]+)`/g, "$1")
    .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1")
    .replace(/^#{1,6}\s+/gm, "")
    .replace(/^\s*[-*•]\s+/gm, "")
    .replace(/\*\*([^*]+)\*\*/g, "$1")
    .replace(/\*([^*]+)\*/g, "$1")
    .replace(/_{1,2}([^_]+)_{1,2}/g, "$1")
    .replace(/₹\s*(\d)/g, "rupees $1")
    .replace(/\s+/g, " ")
    .trim();
}
