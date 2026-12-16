import crypto from 'node:crypto';
import { E2E_ENV, generateUuidV7 } from './env.js';

export type MomoWebhookStatus = 'confirmed' | 'failed' | 'timed_out' | 'reversed';

export interface SimulatedMomoWebhookInput {
  paymentId: string;
  providerRef: string;
  status: MomoWebhookStatus;
  amountMinor: number;
  currency?: string;
  externalEventId?: string;
  secret?: string;
}

export function buildSignedSimulatorWebhook(input: SimulatedMomoWebhookInput): {
  externalEventId: string;
  rawBody: string;
  signatureHeader: string;
} {
  const externalEventId = input.externalEventId ?? `evt-${generateUuidV7()}`;
  const payload = {
    event_id: externalEventId,
    payment_id: input.paymentId,
    provider: 'simulator',
    provider_ref: input.providerRef,
    status: input.status,
    amount_minor: input.amountMinor,
    currency: input.currency ?? 'GHS',
    occurred_at_utc: new Date().toISOString(),
  };
  const rawBody = JSON.stringify(payload);
  const secret = input.secret ?? E2E_ENV.momoWebhookSecret;
  const signatureHeader = crypto
    .createHmac('sha256', secret)
    .update(rawBody, 'utf8')
    .digest('hex');

  return { externalEventId, rawBody, signatureHeader };
}

export async function dispatchSimulatedMomoWebhook(
  input: SimulatedMomoWebhookInput,
  apiBaseUrl: string = E2E_ENV.apiBaseUrl,
): Promise<{ status: number; bodyText: string }> {
  const { externalEventId, rawBody, signatureHeader } = buildSignedSimulatorWebhook(input);
  const res = await fetch(`${apiBaseUrl}/api/v1/webhooks/momo/simulator`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
      'X-Esisama-Signature': signatureHeader,
      'X-Webhook-Event-Id': externalEventId,
    },
    body: rawBody,
  });
  return { status: res.status, bodyText: await res.text() };
}
