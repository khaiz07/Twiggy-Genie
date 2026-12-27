import assert from "node:assert/strict";
import { describe, it } from "node:test";
import {
  createMicRecorderController,
  MIC_ENDED_ERROR_MESSAGE,
  RECORDING_FAILED_ERROR_MESSAGE,
  type MediaStreamLike,
  type MediaTrackLike,
  type RecorderLike,
} from "../src/utils/voice.ts";

interface FakeTrack extends MediaTrackLike {
  stoppedCount: number;
  triggerEnded: () => void;
}

function makeFakeTrack(): FakeTrack {
  const track: FakeTrack = {
    onended: null,
    stoppedCount: 0,
    stop() {
      track.stoppedCount += 1;
    },
    triggerEnded() {
      if (track.onended) {
        track.onended.call({} as MediaStreamTrack, {} as Event);
      }
    },
  };
  return track;
}

function makeFakeStream(trackCount = 1): { stream: MediaStreamLike; tracks: FakeTrack[] } {
  const tracks = Array.from({ length: trackCount }, () => makeFakeTrack());
  return { stream: { getTracks: () => tracks }, tracks };
}

function makeFakeRecorder(mimeType = "audio/webm;codecs=opus"): RecorderLike & {
  stopCalls: number;
  startCalls: number;
  fireData: (bytes?: number) => void;
  fireStop: () => void;
  fireError: () => void;
  stateMutable: string;
} {
  const rec = {
    stateMutable: "inactive",
    get state() {
      return rec.stateMutable;
    },
    mimeType,
    stopCalls: 0,
    startCalls: 0,
    ondataavailable: null as ((event: { data?: Blob }) => void) | null,
    onerror: null as ((event?: unknown) => void) | null,
    onstop: null as ((event?: unknown) => void) | null,
    start() {
      rec.startCalls += 1;
      rec.stateMutable = "recording";
    },
    stop() {
      rec.stopCalls += 1;
      rec.stateMutable = "inactive";
    },
    fireData(bytes = 2048) {
      rec.ondataavailable?.({ data: new Blob([new Uint8Array(bytes)], { type: mimeType }) });
    },
    fireStop() {
      rec.stateMutable = "inactive";
      rec.onstop?.();
    },
    fireError() {
      rec.onerror?.();
    },
  };
  return rec;
}

function makeFakeTimers() {
  let nextId = 1;
  let now = 1000;
  const active = new Map<number, () => void>();
  return {
    nowFn: () => now,
    advance(ms: number) {
      now += ms;
      for (const fn of [...active.values()]) fn();
    },
    setIntervalFn: (fn: () => void, _ms: number) => {
      const id = nextId++;
      active.set(id, fn);
      return id as unknown as ReturnType<typeof setInterval>;
    },
    clearIntervalFn: (id: ReturnType<typeof setInterval>) => {
      active.delete(id as unknown as number);
    },
    get activeCount() {
      return active.size;
    },
  };
}

describe("createMicRecorderController", () => {
  it("prevents rapid double-clicks from acquiring multiple microphone streams", async () => {
    let gumCalls = 0;
    let resolveGum!: (s: MediaStreamLike) => void;
    const { stream, tracks } = makeFakeStream(1);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    const recordingEvents: boolean[] = [];

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: () => {
        gumCalls += 1;
        return new Promise<MediaStreamLike>((res) => {
          resolveGum = res;
        });
      },
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: (r) => recordingEvents.push(r),
      onSecondsChange: () => {},
      onError: () => {},
      onRecorded: () => {},
    });

    const p1 = controller.start();
    assert.equal(controller.isStarting, true);
    const p2 = controller.start();
    const p3 = controller.toggle();
    assert.equal(gumCalls, 1);

    resolveGum(stream);
    await Promise.all([p1, p2, p3]);

    assert.equal(controller.isStarting, false);
    assert.equal(controller.isRecording, true);
    assert.equal(rec.startCalls, 1);
    assert.equal(tracks[0].stoppedCount, 0);
    assert.deepEqual(recordingEvents, [true]);
    controller.dispose();
  });

  it("resets starting lock on getUserMedia rejection and allows retry", async () => {
    let attempt = 0;
    const { stream } = makeFakeStream(1);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    const errors: Array<string | null> = [];

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => {
        attempt += 1;
        if (attempt === 1) {
          throw Object.assign(new Error("denied"), { name: "NotAllowedError" });
        }
        return stream;
      },
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: (msg) => errors.push(msg),
      onRecorded: () => {},
    });

    await controller.start();
    assert.equal(controller.isStarting, false);
    assert.equal(controller.isRecording, false);
    assert.match(errors.at(-1) ?? "", /permission was denied/i);

    await controller.start();
    assert.equal(controller.isStarting, false);
    assert.equal(controller.isRecording, true);
    assert.equal(rec.startCalls, 1);
    controller.dispose();
  });

  it("stops acquired stream immediately if cancelled while getUserMedia is pending", async () => {
    let resolveGum!: (s: MediaStreamLike) => void;
    const { stream, tracks } = makeFakeStream(2);
    let recorderCreated = false;
    let recordedCalls = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: () =>
        new Promise<MediaStreamLike>((res) => {
          resolveGum = res;
        }),
      createRecorder: () => {
        recorderCreated = true;
        return makeFakeRecorder();
      },
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: () => {},
      onRecorded: () => {
        recordedCalls += 1;
      },
    });

    const p = controller.start();
    assert.equal(controller.isStarting, true);
    controller.stop({ cancel: true });

    resolveGum(stream);
    await p;

    assert.equal(controller.isStarting, false);
    assert.equal(controller.isRecording, false);
    assert.equal(recorderCreated, false);
    assert.equal(recordedCalls, 0);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(tracks[1].stoppedCount, 1);
  });

  it("stops acquired stream immediately if disposed while getUserMedia is pending", async () => {
    let resolveGum!: (s: MediaStreamLike) => void;
    const { stream, tracks } = makeFakeStream(1);
    let callbacksAfterDispose = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: () =>
        new Promise<MediaStreamLike>((res) => {
          resolveGum = res;
        }),
      createRecorder: () => makeFakeRecorder(),
      onRecordingChange: () => {
        callbacksAfterDispose += 1;
      },
      onSecondsChange: () => {
        callbacksAfterDispose += 1;
      },
      onError: () => {},
      onRecorded: () => {
        callbacksAfterDispose += 1;
      },
    });

    const p = controller.start();
    controller.dispose();
    assert.equal(controller.isStarting, false);

    resolveGum(stream);
    await p;

    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(callbacksAfterDispose, 0);
  });

  it("stops tracks and resets lock when MediaRecorder.start throws", async () => {
    const { stream, tracks } = makeFakeStream(2);
    const rec = makeFakeRecorder();
    rec.start = () => {
      throw Object.assign(new Error("unsupported"), { name: "NotSupportedError" });
    };
    const errors: Array<string | null> = [];
    const recordings: boolean[] = [];

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      onRecordingChange: (r) => recordings.push(r),
      onSecondsChange: () => {},
      onError: (msg) => errors.push(msg),
      onRecorded: () => {},
    });

    await controller.start();
    assert.equal(controller.isStarting, false);
    assert.equal(controller.isRecording, false);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(tracks[1].stoppedCount, 1);
    assert.equal(recordings.at(-1), false);
    assert.match(errors.at(-1) ?? "", /not supported/i);
  });

  it("handles forced track.onended safely, releases remaining tracks, resets timer, and prevents duplicate upload", async () => {
    const { stream, tracks } = makeFakeStream(2);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    const errors: Array<string | null> = [];
    const seconds: number[] = [];
    const recordings: boolean[] = [];
    let recordedCalls = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: (r) => recordings.push(r),
      onSecondsChange: (s) => seconds.push(s),
      onError: (msg) => errors.push(msg),
      onRecorded: () => {
        recordedCalls += 1;
      },
    });

    await controller.start();
    timers.advance(4000);
    rec.fireData(2048);

    // Simulate OS/hardware forcibly ending track 0.
    tracks[0].triggerEnded();
    // Simulate duplicate ended & delayed onstop events.
    tracks[1].triggerEnded();
    rec.fireStop();

    assert.equal(controller.isRecording, false);
    assert.equal(timers.activeCount, 0);
    assert.equal(rec.stopCalls, 1);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(tracks[1].stoppedCount, 1);
    assert.equal(tracks[0].onended, null);
    assert.equal(tracks[1].onended, null);
    assert.equal(seconds.at(-1), 0);
    assert.equal(recordings.at(-1), false);
    assert.equal(errors.at(-1), MIC_ENDED_ERROR_MESSAGE);
    assert.equal(recordedCalls, 0);
  });

  it("normal stop detaches track.onended, releases tracks, and transcribes exactly once", async () => {
    const { stream, tracks } = makeFakeStream(1);
    const rec = makeFakeRecorder("audio/webm;codecs=opus");
    const timers = makeFakeTimers();
    const errors: Array<string | null> = [];
    const recorded: Array<{ chunks: Blob[]; mime: string }> = [];

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: (msg) => errors.push(msg),
      onRecorded: (chunks, mime) => recorded.push({ chunks, mime }),
    });

    await controller.start();
    rec.fireData(2048);
    await controller.toggle(); // triggers rec.stop()
    assert.equal(rec.stopCalls, 1);

    rec.fireStop();
    rec.fireStop(); // duplicate onstop must be ignored

    assert.equal(tracks[0].onended, null);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(timers.activeCount, 0);
    assert.equal(recorded.length, 1);
    assert.equal(recorded[0].mime, "audio/webm;codecs=opus");
    assert.deepEqual(errors, [null]);
  });

  it("recorder.onerror cleans up and prevents duplicate onstop upload", async () => {
    const { stream, tracks } = makeFakeStream(1);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    const errors: Array<string | null> = [];
    let recordedCalls = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: (msg) => errors.push(msg),
      onRecorded: () => {
        recordedCalls += 1;
      },
    });

    await controller.start();
    rec.fireError();
    rec.fireStop();

    assert.equal(controller.isRecording, false);
    assert.equal(timers.activeCount, 0);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(errors.at(-1), RECORDING_FAILED_ERROR_MESSAGE);
    assert.equal(recordedCalls, 0);
  });

  it("auto-stops at maxDurationSeconds and invokes onRecorded once", async () => {
    const { stream, tracks } = makeFakeStream(1);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    let recordedCalls = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      maxDurationSeconds: 5,
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: () => {},
      onRecorded: () => {
        recordedCalls += 1;
      },
    });

    await controller.start();
    rec.fireData(4096);
    timers.advance(5000);
    assert.equal(rec.stopCalls, 1);
    rec.fireStop();

    assert.equal(recordedCalls, 1);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(timers.activeCount, 0);
  });

  it("dispose while recording stops recorder, releases tracks, clears timer, and skips upload", async () => {
    const { stream, tracks } = makeFakeStream(2);
    const rec = makeFakeRecorder();
    const timers = makeFakeTimers();
    let recordedCalls = 0;

    const controller = createMicRecorderController({
      isSupported: () => true,
      pickMimeType: () => "audio/webm;codecs=opus",
      getUserMedia: async () => stream,
      createRecorder: () => rec,
      setIntervalFn: timers.setIntervalFn,
      clearIntervalFn: timers.clearIntervalFn,
      nowFn: timers.nowFn,
      onRecordingChange: () => {},
      onSecondsChange: () => {},
      onError: () => {},
      onRecorded: () => {
        recordedCalls += 1;
      },
    });

    await controller.start();
    rec.fireData(2048);
    controller.dispose();
    rec.fireStop();

    assert.equal(controller.isRecording, false);
    assert.equal(rec.stopCalls, 1);
    assert.equal(tracks[0].stoppedCount, 1);
    assert.equal(tracks[1].stoppedCount, 1);
    assert.equal(timers.activeCount, 0);
    assert.equal(recordedCalls, 0);
  });
});
