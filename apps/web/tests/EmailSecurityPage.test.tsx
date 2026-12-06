import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { apiRequest } from '../src/api';
import EmailSecurityPage from '../src/EmailSecurityPage';
import type { EmailDetail, EmailGatewayStatus, EmailSummary, User } from '../src/types';

vi.mock('../src/api', async () => {
  const actual = await vi.importActual<typeof import('../src/api')>('../src/api');
  return { ...actual, apiRequest: vi.fn() };
});
const API = '/api/v1/email-security';
const requestMock = vi.mocked(apiRequest);
const admin: User = { id: 'admin-id', email: 'admin@example.invalid', display_name: 'Yönetici', role: 'admin', active: true, permissions: ['email:read', 'email:release'] };
const analyst: User = { ...admin, id: 'analyst-id', role: 'analyst', permissions: ['email:read'] };
const status: EmailGatewayStatus = { messages: { scanned: 1 }, recipients: { quarantined: 2 }, engines_configured: { rspamd: true, clamav: true, phishcatch: false } };
const summary: EmailSummary = {
  id: 'message-1', received_at: '2026-12-06T09:00:00Z', envelope_from: 'sender@external.test', header_from: 'Sender <sender@external.test>',
  subject: 'Fatura', size_bytes: 2048, state: 'scanned', verdict: 'suspicious', recipient_states: { quarantined: 2 }, finding_codes: ['url_needs_review'],
};
const detail: EmailDetail = {
  ...summary, content_sha256: 'a'.repeat(64), message_id_header: '<x@external.test>', client_address: '203.0.113.5', client_helo: 'mx.test',
  policy_version: 'email-policy-v1', scanned_at: '2026-12-06T09:00:05Z', scan_attempts: 1, last_error: null,
  analysis: {
    findings: [{ code: 'url_needs_review', severity: 'suspicious', source: 'phishcatch', detail: 'https://odd.test/' }],
    attachments: [{ filename: 'fatura.pdf', declared_type: 'application/pdf', detected_type: 'pdf', size: 1000, sha256: 'b'.repeat(64) }],
    engines: { rspamd: { action: 'no action', score: 1.2, authentication: ['R_SPF_FAIL'] }, clamav: { result: 'no_detection' }, phishcatch: { urls: [{ url: 'https://odd.test/', verdict: 'unknown' }] } },
  },
  recipients: [
    { id: 'r-alice', address: 'alice@lab.test', state: 'quarantined', released_by: null, release_reason: null, released_at: null, delivery_attempts: 0, delivery_error: null, delivered_at: null },
    { id: 'r-bob', address: 'bob@lab.test', state: 'quarantined', released_by: null, release_reason: null, released_at: null, delivery_attempts: 0, delivery_error: null, delivered_at: null },
  ],
};

function arrange() {
  requestMock.mockImplementation(async <T,>(path: string, request?: { method?: string; body?: unknown }): Promise<T> => {
    if (path === `${API}/status`) return status as T;
    if (path.startsWith(`${API}/messages?`)) return [summary] as T;
    if (path === `${API}/messages/message-1`) return detail as T;
    if (path.endsWith('/release') && request?.method === 'POST') return { ...detail.recipients[0], state: 'release_authorized' } as T;
    throw new Error(`Unexpected test request: ${path}`);
  });
}
beforeEach(() => { requestMock.mockReset(); });

describe('Email security quarantine review', () => {
  it('lists held mail with recipient states and opens findings without rendering the body', async () => {
    arrange();
    render(<EmailSecurityPage user={analyst} />);
    expect(await screen.findByText('Fatura')).toBeTruthy();
    expect(screen.getByText('Karantinada: 2')).toBeTruthy();
    expect(screen.getByText('PhishCatch (yok)')).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'Fatura ayrıntısını aç' }));
    expect(await screen.findByText('Bağlantı incelenmeli (PhishCatch karar veremedi)')).toBeTruthy();
    expect(screen.getByText('R_SPF_FAIL')).toBeTruthy();
    expect(screen.getByText('fatura.pdf')).toBeTruthy();
    // Analysts may read but not release.
    expect(screen.queryByRole('button', { name: 'Teslim et' })).toBeNull();
  });

  it('releases one recipient with a reason bound to the reviewed content hash', async () => {
    arrange();
    render(<EmailSecurityPage user={admin} />);
    fireEvent.click(await screen.findByRole('button', { name: 'Fatura ayrıntısını aç' }));
    const aliceRow = (await screen.findByText('alice@lab.test')).closest('tr')!;
    fireEvent.click(within(aliceRow).getByRole('button', { name: 'Teslim et' }));
    const confirm = screen.getByRole('button', { name: 'Teslimi onayla' }) as HTMLButtonElement;
    expect(confirm.disabled).toBe(true);
    fireEvent.change(screen.getByLabelText('Gerekçe (en az 10 karakter)'), { target: { value: 'Gönderen ve bağlantı doğrulandı.' } });
    fireEvent.click(confirm);
    await waitFor(() => expect(requestMock).toHaveBeenCalledWith(
      `${API}/messages/message-1/recipients/r-alice/release`,
      { method: 'POST', body: { reason: 'Gönderen ve bağlantı doğrulandı.', content_sha256: 'a'.repeat(64) } },
    ));
    expect(requestMock.mock.calls.filter(([path]) => String(path).endsWith('/release'))).toHaveLength(1);
  });
});
