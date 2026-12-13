import { once } from "node:events";
import { SMTPServer } from "smtp-server";
import Nodemailer from "next-auth/providers/nodemailer";
import { afterEach, describe, expect, it, vi } from "vitest";
import { sendMail } from "../src/lib/mail";

vi.mock("server-only", () => ({}));

afterEach(() => vi.unstubAllEnvs());

async function smtpSink() {
  const messages: string[] = [];
  const recipients: string[] = [];
  const server = new SMTPServer({
    disabledCommands: ["STARTTLS"],
    allowInsecureAuth: true,
    onAuth(auth, _session, callback) {
      if (auth.username !== "local:user" || auth.password !== "test@password") {
        callback(new Error("Invalid test credentials"));
        return;
      }
      callback(null, { user: auth.username });
    },
    onRcptTo(address, _session, callback) {
      if (address.address === "refused@example.test") {
        callback(Object.assign(new Error("Recipient refused"), { responseCode: 550 }));
        return;
      }
      recipients.push(address.address);
      callback();
    },
    onData(stream, _session, callback) {
      const chunks: Buffer[] = [];
      stream.on("data", (chunk: Buffer) => chunks.push(chunk));
      stream.on("end", () => {
        messages.push(Buffer.concat(chunks).toString("utf8"));
        callback();
      });
    },
  });
  server.listen(0, "127.0.0.1");
  await once(server.server, "listening");
  const address = server.server.address();
  if (!address || typeof address === "string") throw new Error("SMTP listener has no TCP address");
  return {
    messages,
    recipients,
    url: `smtp://local%3Auser:test%40password@127.0.0.1:${address.port}`,
    close: () => new Promise<void>((resolve) => server.close(resolve)),
  };
}

describe("SMTP mail", () => {
  it("delivers transactional text and the Auth.js sign-in link", async () => {
    const smtp = await smtpSink();
    vi.stubEnv("EMAIL_SERVER", smtp.url);
    vi.stubEnv("EMAIL_FROM", "TrustMCP <no-reply@example.test>");
    try {
      expect(await sendMail({
        to: "teammate@example.test",
        subject: "TrustMCP invitation",
        text: "Accept: https://trust.example.test/invite/local-token",
      })).toEqual({ sent: true });
      const config = { server: smtp.url, from: process.env.EMAIL_FROM };
      const provider = { ...Nodemailer(config), ...config };
      const url = "https://trust.example.test/api/auth/callback/nodemailer?token=local-token";
      await provider.sendVerificationRequest({
        identifier: "teammate@example.test",
        url,
        expires: new Date(Date.now() + 60_000),
        provider,
        token: "local-token",
        theme: {},
        request: new Request("https://trust.example.test"),
      });
      expect(smtp.recipients).toEqual(["teammate@example.test", "teammate@example.test"]);
      expect(smtp.messages).toHaveLength(2);
      expect(smtp.messages[0]).toContain("From: TrustMCP <no-reply@example.test>");
      expect(smtp.messages[0]).toContain("To: teammate@example.test");
      expect(smtp.messages[0]).toContain("Subject: TrustMCP invitation");
      expect(smtp.messages[0]).toContain("Accept: https://trust.example.test/invite/local-token");
      expect(smtp.messages[1]).toContain("Subject: Sign in to trust.example.test");
      expect(smtp.messages[1]).toContain(url);
      expect(smtp.messages[1]).toContain("Content-Type: multipart/alternative");
    } finally {
      await smtp.close();
    }
  });

  it.each(["transactional", "sign-in"])("propagates SMTP rejection for %s mail", async (kind) => {
    const smtp = await smtpSink();
    vi.stubEnv("EMAIL_SERVER", smtp.url);
    vi.stubEnv("EMAIL_FROM", "no-reply@example.test");
    try {
      const config = { server: smtp.url, from: process.env.EMAIL_FROM };
      const provider = { ...Nodemailer(config), ...config };
      const delivery = kind === "transactional"
        ? sendMail({ to: "refused@example.test", subject: "Access decision", text: "Denied" })
        : provider.sendVerificationRequest({
          identifier: "refused@example.test",
          url: "https://trust.example.test/api/auth/callback/nodemailer?token=local-token",
          expires: new Date(Date.now() + 60_000),
          provider,
          token: "local-token",
          theme: {},
          request: new Request("https://trust.example.test"),
        });
      await expect(delivery).rejects.toThrow("Recipient refused");
      expect(smtp.messages).toEqual([]);
      expect(smtp.recipients).toEqual([]);
    } finally {
      await smtp.close();
    }
  });
});
