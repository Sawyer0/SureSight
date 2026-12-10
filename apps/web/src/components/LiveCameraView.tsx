"use client";

import { useCallback, useEffect, useRef, useState } from "react";
import Image from "next/image";
import { api } from "@/lib/api";
import { strings } from "@/strings";

type LiveCameraViewProps = { ticket: string; snapshotUrl?: string };
type ViewState = "connecting" | "live" | "failed" | "ended";
const ICE_SERVERS: RTCIceServer[] = [{ urls: "stun:stun.l.google.com:19302" }];

function trustedSnapshotUrl(value: string | undefined): string | null {
  if (value === undefined) return null;
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? url.toString() : null;
  } catch {
    return null;
  }
}

function waitForIceGathering(peer: RTCPeerConnection): Promise<void> {
  if (peer.iceGatheringState === "complete") return Promise.resolve();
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
    const cleanup = (): void => {
      window.clearTimeout(timeout);
      peer.removeEventListener("icegatheringstatechange", changed);
    };
    peer.addEventListener("icegatheringstatechange", changed);
  });
}

export function LiveCameraView({ ticket, snapshotUrl: suppliedSnapshot }: LiveCameraViewProps) {
  const videoRef = useRef<HTMLVideoElement>(null);
  const peerRef = useRef<RTCPeerConnection | null>(null);
  const sessionIdRef = useRef<string | null>(null);
  const closingRef = useRef(false);
  const [state, setState] = useState<ViewState>("connecting");
  const [secondsLeft, setSecondsLeft] = useState<number | null>(null);
  const snapshotUrl = trustedSnapshotUrl(suppliedSnapshot);

  const closeSession = useCallback(async (): Promise<void> => {
    const peer = peerRef.current;
    peerRef.current = null;
    peer?.close();
    const sessionId = sessionIdRef.current;
    sessionIdRef.current = null;
    if (sessionId === null || closingRef.current) return;
    closingRef.current = true;
    try {
      await api.stopLiveSession(sessionId);
    } catch {
      // The server expiry loop is the cleanup backstop if the browser is offline.
    } finally {
      closingRef.current = false;
    }
  }, []);

  useEffect(() => {
    let mounted = true;
    let timer: number | null = null;
    const videoElement = videoRef.current;
    async function connect(): Promise<void> {
      try {
        const peer = new RTCPeerConnection({ iceServers: ICE_SERVERS });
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
            void closeSession();
          }
        };
        const offer = await peer.createOffer();
        await peer.setLocalDescription(offer);
        await waitForIceGathering(peer);
        if (!peer.localDescription?.sdp) throw new Error("The browser did not create an SDP offer");
        const session = await api.startLiveSession(ticket, peer.localDescription.sdp);
        if (!mounted) {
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
            void closeSession();
            setState("ended");
          }
        }, 250);
        await peer.setRemoteDescription({ type: "answer", sdp: session.answer_sdp });
      } catch {
        if (mounted) setState("failed");
        await closeSession();
      }
    }
    void connect();
    const onPageHide = (): void => { void closeSession(); };
    window.addEventListener("pagehide", onPageHide);
    return () => {
      mounted = false;
      if (timer !== null) window.clearInterval(timer);
      window.removeEventListener("pagehide", onPageHide);
      void closeSession();
      if (videoElement !== null) videoElement.srcObject = null;
    };
  }, [ticket, closeSession]);

  async function stop(): Promise<void> {
    await closeSession();
    setState("ended");
  }

  return <div className="mt-6">
    {state === "connecting" && <p className="text-slate-600" role="status" aria-live="polite">{strings.liveConnecting}</p>}
    {state === "live" && <p className="mb-3 text-sm font-semibold text-warning" role="status">{strings.liveTimeRemaining(secondsLeft ?? 0)}</p>}
    <video ref={videoRef} autoPlay playsInline className="aspect-video w-full rounded-xl bg-slate-950" aria-label={strings.liveVideoLabel} />
    {state === "live" && <button className="button button-secondary mt-4" onClick={() => { void stop(); }} type="button">{strings.liveStop}</button>}
    {(state === "failed" || state === "ended") && <div className="mt-5" role="status" aria-live="polite">
      <p>{state === "failed" ? strings.liveUnavailable : strings.liveEnded}</p>
      {snapshotUrl !== null
        ? <Image className="mt-4 aspect-video w-full rounded-xl object-contain" src={snapshotUrl} alt={strings.liveSnapshotAlt} width={1280} height={720} unoptimized />
        : <p className="mt-2 text-sm text-slate-600">{strings.liveSnapshotInCameraCheck}</p>}
    </div>}
  </div>;
}
