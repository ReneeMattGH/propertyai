"use client";

import React, { useState } from "react";
import { getSupabaseClient } from "@/lib/admin/supabase";

/**
 * Sets or resets the password of an existing account through the email
 * one-time code the portal already uses for sign-in.
 *
 * Proving control of the mailbox is the same check a recovery link makes, but
 * a code works on every host the portal runs on (local, preview, production)
 * without registering each one as a Supabase redirect URL. No account is ever
 * created here (`shouldCreateUser: false`), and the founder role is still
 * decided on the server: a new password grants no access by itself.
 */
type Stage = "email" | "code" | "password" | "done";

const MIN_PASSWORD = 12;

export function passwordProblem(password: string, confirm: string): string | null {
  if (password.length < MIN_PASSWORD) return `Use at least ${MIN_PASSWORD} characters.`;
  if (!/[a-zA-Z]/.test(password) || !/[0-9]/.test(password)) {
    return "Use both letters and numbers.";
  }
  if (password !== confirm) return "The two passwords do not match.";
  return null;
}

const inputClass =
  "mt-1.5 h-10 w-full rounded-[8px] border border-white/15 bg-black/30 px-3 font-body text-[13px] text-white outline-none focus:border-[#2a7857]";
const labelClass = "block font-body text-[10px] uppercase tracking-[0.14em] text-white/60";
const buttonClass =
  "w-full rounded-[9px] bg-[#1f5e44] py-2.5 font-body text-[11px] font-semibold uppercase tracking-[0.14em] text-white transition-colors hover:bg-[#2a7857] disabled:opacity-60";

export default function OpsPasswordSetup({
  initialEmail,
  onFinished,
  onCancel,
}: {
  initialEmail: string;
  onFinished: () => void;
  onCancel: () => void;
}) {
  const [stage, setStage] = useState<Stage>("email");
  const [email, setEmail] = useState(initialEmail);
  const [code, setCode] = useState("");
  const [password, setPassword] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const run = async (work: () => Promise<void>) => {
    if (busy) return;
    setBusy(true);
    setError(null);
    try {
      await work();
    } catch (caught) {
      setError(caught instanceof Error ? caught.message : "Something went wrong. Try again.");
    } finally {
      setBusy(false);
    }
  };

  const sendCode = (event: React.FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const normalized = email.trim().toLowerCase();
      const { error: sendError } = await getSupabaseClient().auth.signInWithOtp({
        email: normalized,
        options: { shouldCreateUser: false },
      });
      // Supabase refuses unknown addresses when shouldCreateUser is false.
      // Show the same neutral message either way so this form cannot be used
      // to find out which addresses have accounts; only rate limits surface.
      if (sendError && /rate|too many|security purposes/i.test(sendError.message)) {
        throw new Error(sendError.message);
      }
      setEmail(normalized);
      setNotice(
        `If ${normalized} has a Creston account, a sign-in code is on its way. Enter it below.`,
      );
      setStage("code");
    });
  };

  const verifyCode = (event: React.FormEvent) => {
    event.preventDefault();
    void run(async () => {
      const { error: verifyError } = await getSupabaseClient().auth.verifyOtp({
        email,
        token: code.trim(),
        type: "email",
      });
      if (verifyError) throw new Error("That code is not valid or has expired. Request a new one.");
      setNotice(null);
      setStage("password");
    });
  };

  const savePassword = (event: React.FormEvent) => {
    event.preventDefault();
    const problem = passwordProblem(password, confirm);
    if (problem) {
      setError(problem);
      return;
    }
    void run(async () => {
      const { error: updateError } = await getSupabaseClient().auth.updateUser({ password });
      if (updateError) throw new Error(updateError.message);
      setPassword("");
      setConfirm("");
      setStage("done");
    });
  };

  return (
    <div className="mt-6 space-y-4">
      {stage === "email" && (
        <form onSubmit={sendCode} className="space-y-4">
          <p className="font-body text-[12px] leading-5 text-white/65">
            Set a password for the first time, or reset a forgotten one. We email a one-time code
            to prove the address is yours.
          </p>
          <div>
            <label htmlFor="ops-setup-email" className={labelClass}>Staff Email</label>
            <input
              id="ops-setup-email"
              type="email"
              required
              autoComplete="email"
              value={email}
              onChange={(e) => setEmail(e.target.value)}
              className={inputClass}
            />
          </div>
          <button type="submit" disabled={busy} className={buttonClass}>
            {busy ? "Sending…" : "Email me a code"}
          </button>
        </form>
      )}

      {stage === "code" && (
        <form onSubmit={verifyCode} className="space-y-4">
          <div>
            <label htmlFor="ops-setup-code" className={labelClass}>Code from the email</label>
            <input
              id="ops-setup-code"
              inputMode="numeric"
              autoComplete="one-time-code"
              required
              value={code}
              onChange={(e) => setCode(e.target.value.replace(/\s/g, ""))}
              className={inputClass}
            />
          </div>
          <button type="submit" disabled={busy || code.length < 6} className={buttonClass}>
            {busy ? "Checking…" : "Verify code"}
          </button>
          <button
            type="button"
            onClick={() => {
              setCode("");
              setStage("email");
            }}
            className="w-full font-body text-[11px] text-white/55 hover:text-white"
          >
            Use a different email or send a new code
          </button>
        </form>
      )}

      {stage === "password" && (
        <form onSubmit={savePassword} className="space-y-4">
          <p className="font-body text-[12px] leading-5 text-white/65">
            Code accepted for {email}. Choose a password of at least {MIN_PASSWORD} characters with
            letters and numbers.
          </p>
          <div>
            <label htmlFor="ops-setup-password" className={labelClass}>New password</label>
            <input
              id="ops-setup-password"
              type="password"
              required
              autoComplete="new-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              className={inputClass}
            />
          </div>
          <div>
            <label htmlFor="ops-setup-confirm" className={labelClass}>Repeat password</label>
            <input
              id="ops-setup-confirm"
              type="password"
              required
              autoComplete="new-password"
              value={confirm}
              onChange={(e) => setConfirm(e.target.value)}
              className={inputClass}
            />
          </div>
          <button type="submit" disabled={busy} className={buttonClass}>
            {busy ? "Saving…" : "Save password"}
          </button>
        </form>
      )}

      {stage === "done" && (
        <div className="space-y-4">
          <p className="rounded-[8px] border border-[#2a7857]/40 bg-[#1f5e44]/25 px-3 py-2 font-body text-[12px] text-[#bfe9d4]">
            Password saved. From now on you can sign in to /ops with {email} and this password.
          </p>
          <button type="button" onClick={onFinished} className={buttonClass}>
            Continue to /ops
          </button>
        </div>
      )}

      {notice && stage === "code" && (
        <p className="font-body text-[11.5px] leading-5 text-white/65">{notice}</p>
      )}
      {error && (
        <p role="alert" className="rounded-[8px] border border-red-400/30 bg-red-950/60 px-3 py-2 font-body text-[11.5px] text-red-200">
          {error}
        </p>
      )}

      {stage !== "done" && (
        <button
          type="button"
          onClick={onCancel}
          className="w-full font-body text-[11px] text-white/55 hover:text-white"
        >
          Back to password sign-in
        </button>
      )}
    </div>
  );
}
