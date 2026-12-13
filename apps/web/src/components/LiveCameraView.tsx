"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Image from "next/image";
import { api } from "@/lib/api";
import { strings } from "@/strings";

export type NormalizedCrop = [number, number, number, number];
type LiveCameraViewProps = {
  ticket: string;
  onOffline?: () => void;
  cropSelection?: { bbox: NormalizedCrop | null; onChange: (bbox: NormalizedCrop) => void };
  onStateChange?: (state: ViewState) => void;
};
type ViewState = "connecting" | "live" | "failed" | "ended";
const ICE_SERVERS: RTCIceServer[] = [{ urls: "stun:stun.l.google.com:19302" }];

function drawPoint(clientX: number, clientY: number, rect: DOMRect): [number, number] {
  return [
    Math.min(1, Math.max(0, (clientX - rect.left) / rect.width)),
    Math.min(1, Math.max(0, (clientY - rect.top) / rect.height)),
  ];
}

function normalizedRectangle(
  start: [number, number],
  end: [number, number],
): NormalizedCrop {
  const minimum = 0.04;
  let left = Math.min(start[0], end[0]);
  let right = Math.max(start[0], end[0]);
  let top = Math.min(start[1], end[1]);
  let bottom = Math.max(start[1], end[1]);
  if (right - left < minimum) {
    if (left + minimum <= 1) right = left + minimum;
    else left = 1 - minimum;
  }
  if (bottom - top < minimum) {
    if (top + minimum <= 1) bottom = top + minimum;
    else top = 1 - minimum;
  }
  return [left, top, right, bottom];
}

function trustedSnapshotUrl(ticket: string): string | null {
  try {
    const payload = ticket.split(".")[1];
    if (payload === undefined) return null;
    const normalized = payload.replace(/-/g, "+").replace(/_/g, "/");
    const decoded = atob(normalized.padEnd(Math.ceil(normalized.length / 4) * 4, "="));
    const claims: unknown = JSON.parse(decoded);
    if (typeof claims !== "object" || claims === null || !("snapshot_url" in claims)) return null;
    const value = (claims as { snapshot_url?: unknown }).snapshot_url;
    if (typeof value !== "string") return null;
    const url = new URL(value);
    return url.protocol === "https:" && url.username === "" && url.password === ""
      && (url.hostname === "amazonaws.com" || url.hostname.endsWith(".amazonaws.com"))
      ? url.toString()
      : null;
  } catch {
    return null;
  }
}

function waitForIceGathering(peer: RTCPeerConnection, signal: AbortSignal): Promise<void> {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
  if (signal.aborted) return Promise.reject(new Error("ICE gathering was cancelled"));
  return new Promise((resolve, reject) => {
    const timeout = window.setTimeout(() => {
      cleanup();
      reject(new Error("ICE gathering timed out"));
    }, 15000);
    const changed = (): void => {
      if (peer.iceGatheringState === "complete") {
        cleanup();
        resolve();
      }
    };
    const aborted = (): void => {
      cleanup();
      reject(new Error("ICE gathering was cancelled"));
    };
    const cleanup = (): void => {
      window.clearTimeout(timeout);
      peer.removeEventListener("icegatheringstatechange", changed);
      signal.removeEventListener("abort", aborted);
    };
    peer.addEventListener("icegatheringstatechange", changed);
    signal.addEventListener("abort", aborted, { once: true });
    if (signal.aborted) aborted();
    else if (peer.iceGatheringState === "complete") changed();
  });
}

export function LiveCameraView({ ticket, onOffline, cropSelection, onStateChange }: LiveCameraViewProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const peerRef = useRef<RTCPeerConnection | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const [state, setState] = useState<ViewState>("connecting");
  const [offline, setOffline] = useState(false);
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const snapshotUrl = trustedSnapshotUrl(ticket);
  const drawStartRef = useRef<[number, number] | null>(null);

  useEffect(() => { onStateChange?.(state); }, [onStateChange, state]);

  const closeSession = useCallback(async (expectedPeer?: RTCPeerConnection): Promise<void> => {
    if (expectedPeer !== undefined && peerRef.current !== expectedPeer) {
      expectedPeer.close();
      return;
    }
    const peer = peerRef.current;
    peerRef.current = null;
    peer?.close();
    const sessionId = sessionIdRef.current;
    sessionIdRef.current = null;
    if (sessionId === null) return;
    try {
      await api.stopLiveSession(sessionId);
    } catch {
      // The server expiry loop is the cleanup backstop if the browser is offline.
    }
  }, []);

  useEffect(() => {
    let mounted = true;
    let timer: number | null = null;
    const controller = new AbortController();
    let effectPeer: RTCPeerConnection | null = null;
    const videoElement = videoRef.current;
    async function connect(): Promise<void> {
      try {
        const peer = new RTCPeerConnection({ iceServers: ICE_SERVERS });
        effectPeer = peer;
        peerRef.current = peer;
        peer.addTransceiver("video", { direction: "recvonly" });
        peer.ontrack = (event): void => {
          if (!mounted || videoRef.current === null) return;
          videoRef.current.srcObject = event.streams[0] ?? new MediaStream([event.track]);
          setState("live");
        };
        peer.onconnectionstatechange = (): void => {
          if (mounted && ["failed", "disconnected"].includes(peer.connectionState)) {
            setState("failed");
            void closeSession(peer);
          }
        };
        const offer = await peer.createOffer();
        if (!mounted || controller.signal.aborted) return;
        await peer.setLocalDescription(offer);
        if (!mounted || controller.signal.aborted) return;
        await waitForIceGathering(peer, controller.signal);
        if (!mounted || controller.signal.aborted) return;
        if (!peer.localDescription?.sdp) throw new Error("The browser did not create an SDP offer");
        if (!mounted || controller.signal.aborted) return;
        const session = await api.startLiveSession(ticket, peer.localDescription.sdp);
        if (!mounted || controller.signal.aborted) {
          await api.stopLiveSession(session.session_id);
          return;
        }
        sessionIdRef.current = session.session_id;
        const deadline = Date.now() + session.expires_in_seconds * 1000;
        setSecondsLeft(session.expires_in_seconds);
        timer = window.setInterval(() => {
          const remaining = Math.max(0, Math.ceil((deadline - Date.now()) / 1000));
          setSecondsLeft(remaining);
          if (remaining === 0) {
            if (timer !== null) window.clearInterval(timer);
            void closeSession(peer);
            setState("ended");
          }
        }, 250);
        await peer.setRemoteDescription({ type: "answer", sdp: session.answer_sdp });
      } catch (error) {
        if (mounted && !controller.signal.aborted) {
          const isOffline = typeof api.httpStatus === "function" && api.httpStatus(error) === 503;
          setOffline(isOffline);
          if (isOffline) onOffline?.();
          setState("failed");
        }
        if (effectPeer !== null) await closeSession(effectPeer);
      }
    }
    void connect();
    const onPageHide = (): void => {
      if (effectPeer !== null) void closeSession(effectPeer);
    };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      mounted = false;
      controller.abort();
      if (timer !== null) window.clearInterval(timer);
      window.removeEventListener("pagehide", onPageHide);
      if (effectPeer !== null) void closeSession(effectPeer);
      if (videoElement !== null) videoElement.srcObject = null;
    };
  }, [ticket, closeSession, onOffline]);

  async function stop(): Promise<void> {
    await closeSession();
    setState("ended");
  }

  return <div className="mt-6">
    {state === "connecting" && <p className="text-slate-600" role="status" aria-live="polite">{strings.liveConnecting}</p>}
    {state === "live" && <p className="mb-3 text-sm font-semibold text-warning" role="status">{strings.liveTimeRemaining(secondsLeft ?? 0)}</p>}
    <div className="relative">
      <video ref={videoRef} autoPlay playsInline className="aspect-video w-full rounded-xl bg-slate-950" aria-label={strings.liveVideoLabel} />
      {state === "live" && cropSelection !== undefined && <div
        aria-hidden="true"
        className="absolute inset-0 cursor-crosshair touch-none"
        onPointerDown={(event) => {
          const bounds = event.currentTarget.getBoundingClientRect();
          if (bounds.width <= 0 || bounds.height <= 0) return;
          drawStartRef.current = drawPoint(event.clientX, event.clientY, bounds);
          event.currentTarget.setPointerCapture(event.pointerId);
        }}
        onPointerMove={(event) => {
          if (drawStartRef.current === null) return;
          const bounds = event.currentTarget.getBoundingClientRect();
          if (bounds.width <= 0 || bounds.height <= 0) return;
          cropSelection.onChange(normalizedRectangle(
            drawStartRef.current,
            drawPoint(event.clientX, event.clientY, bounds),
          ));
        }}
        onPointerUp={(event) => {
          const start = drawStartRef.current;
          drawStartRef.current = null;
          if (start === null) return;
          const bounds = event.currentTarget.getBoundingClientRect();
          if (bounds.width > 0 && bounds.height > 0) {
            cropSelection.onChange(normalizedRectangle(
              start,
              drawPoint(event.clientX, event.clientY, bounds),
            ));
          }
          if (event.currentTarget.hasPointerCapture(event.pointerId)) {
            event.currentTarget.releasePointerCapture(event.pointerId);
          }
        }}
      >
        {cropSelection.bbox !== null && <div className="absolute border-2 border-emerald-300 bg-emerald-300/20" style={{
          left: `${cropSelection.bbox[0] * 100}%`, top: `${cropSelection.bbox[1] * 100}%`,
          width: `${(cropSelection.bbox[2] - cropSelection.bbox[0]) * 100}%`,
          height: `${(cropSelection.bbox[3] - cropSelection.bbox[1]) * 100}%`,
        }} />}
      </div>}
    </div>
    {state === "live" && <button className="button button-secondary mt-4" onClick={() => { void stop(); }} type="button">{strings.liveStop}</button>}
    {(state === "failed" || state === "ended") && <div className="mt-5" role="status" aria-live="polite">
      <p>{state === "failed"
        ? offline ? strings.liveOffline : strings.liveUnavailable
        : strings.liveEnded}</p>
      {snapshotUrl !== null
        ? <Image className="mt-4 aspect-video w-full rounded-xl object-contain" src={snapshotUrl} alt={strings.liveSnapshotAlt} width={1280} height={720} unoptimized />
        : <p className="mt-2 text-sm text-slate-600">{strings.liveSnapshotInCameraCheck}</p>}
    </div>}
  </div>;
}
