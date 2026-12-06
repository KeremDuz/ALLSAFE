import { useEffect, useState, type FormEvent } from 'react';
import { MailCheck, RefreshCw } from 'lucide-react';
import { apiRequest } from './api';
import './email.css';
import { EmptyState, ErrorNotice, Loading, Modal } from './components';
import { formatDate } from './format';
import type { EmailDetail, EmailFinding, EmailGatewayStatus, EmailRecipient, EmailSummary, EmailVerdict, RecipientState, User } from './types';

const API = '/api/v1/email-security';
type View = 'attention' | 'quarantined' | 'delivered' | 'all';
const views: { id: View; label: string }[] = [
  { id: 'attention', label: 'İncelenecek' },
  { id: 'quarantined', label: 'Karantina' },
  { id: 'delivered', label: 'Teslim edilen' },
  { id: 'all', label: 'Tümü' },
];
const verdictLabels: Record<EmailVerdict, string> = { clean: 'Temiz', suspicious: 'Şüpheli', malicious: 'Zararlı', incomplete: 'İnceleme eksik' };
const verdictClass: Record<EmailVerdict, string> = { clean: 'status-online', suspicious: 'status-offline', malicious: 'status-revoked', incomplete: 'status-offline' };
export const recipientLabels: Record<RecipientState, string> = {
  pending: 'Taranıyor', quarantined: 'Karantinada', release_authorized: 'Teslim onaylandı',
  delivery_queued: 'Teslim kuyruğunda', sending: 'Gönderiliyor', delivered: 'Teslim edildi',
  delivery_failed: 'Teslim başarısız', delivery_uncertain: 'Teslim belirsiz',
};
const severityLabels: Record<EmailFinding['severity'], string> = { malicious: 'Zararlı', suspicious: 'Şüpheli', incomplete: 'Eksik inceleme', info: 'Bilgi' };
export const findingLabels: Record<string, string> = {
  antivirus_detection: 'Antivirüs zararlı yazılım buldu',
  antivirus_unavailable: 'Antivirüs taraması yapılamadı',
  antivirus_unconfigured: 'Antivirüs yapılandırılmadı',
  antivirus_incomplete: 'Antivirüs taraması tamamlanamadı',
  rspamd_reject: 'Spam motoru reddetti',
  rspamd_spam: 'Spam motoru şüpheli buldu',
  rspamd_unavailable: 'Spam/kimlik doğrulama denetimi yapılamadı',
  rspamd_unconfigured: 'Spam motoru yapılandırılmadı',
  phishing_url: 'Phishing bağlantısı',
  url_needs_review: 'Bağlantı incelenmeli (PhishCatch karar veremedi)',
  url_check_failed: 'Bağlantı denetlenemedi',
  phishcatch_unconfigured: 'PhishCatch bağlantısı yapılandırılmadı',
  too_many_urls: 'Bağlantıların hepsi denetlenemedi',
  blocked_attachment_type: 'Çalıştırılabilir veya engelli ek türü',
  active_document_attachment: 'HTML/SVG eki (sahte giriş sayfası olabilir)',
  office_macro: 'Makro içeren Office belgesi',
  extension_content_mismatch: 'Dosya uzantısı içeriğiyle uyuşmuyor',
  pdf_active_content: 'PDF içinde çalıştırılabilir içerik',
  encrypted_archive: 'Parolalı arşiv incelenemedi',
  archive_contains_blocked_type: 'Arşivde engelli dosya türü',
  archive_path_traversal: 'Arşivde güvensiz dosya yolu',
  archive_bomb_risk: 'Arşiv açılım saldırısı riski',
  archive_too_many_entries: 'Arşivde çok fazla dosya',
  archive_unreadable: 'Arşiv okunamadı',
  archive_not_inspected: 'Arşiv türü statik olarak incelenemiyor',
  nested_archive: 'İç içe arşiv',
  unsupported_attachment: 'Desteklenmeyen ek türü',
  undecodable_part: 'Çözülemeyen ileti bölümü',
  too_many_parts: 'İletide çok fazla bölüm',
  html_parse_error: 'HTML gövde ayrıştırılamadı',
};
const errorText = (error: unknown) => error instanceof Error ? error.message : 'İşlem tamamlanamadı. Yeniden deneyin.';
const sizeText = (bytes: number) => bytes < 1024 ? `${bytes} B` : bytes < 1024 ** 2 ? `${(bytes / 1024).toFixed(1)} KB` : `${(bytes / 1024 ** 2).toFixed(1)} MB`;

function VerdictBadge({ verdict }: { verdict: EmailVerdict | null }) {
  return verdict ? <span className={`status-badge ${verdictClass[verdict]}`}><span className="status-dot" />{verdictLabels[verdict]}</span> : <span className="status-badge"><span className="status-dot" />Taranıyor</span>;
}

function recipientSummary(states: EmailSummary['recipient_states']) {
  const parts = Object.entries(states).map(([state, count]) => `${recipientLabels[state as RecipientState] ?? state}: ${count}`);
  return parts.length ? parts.join(' · ') : '—';
}

export default function EmailSecurityPage({ user }: { user: User }) {
  const canRelease = user.permissions.includes('email:release');
  const [view, setView] = useState<View>('attention');
  const [messages, setMessages] = useState<EmailSummary[] | null>(null);
  const [status, setStatus] = useState<EmailGatewayStatus | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [version, setVersion] = useState(0);
  const [selected, setSelected] = useState<string | null>(null);

  useEffect(() => {
    let alive = true;
    setLoading(true);
    Promise.all([
      apiRequest<EmailGatewayStatus>(`${API}/status`),
      apiRequest<EmailSummary[]>(`${API}/messages?view=${view}&limit=100`),
    ]).then(([gateway, list]) => {
      if (!alive) return;
      setStatus(gateway); setMessages(list); setError(null);
    }).catch((problem: unknown) => { if (alive) setError(errorText(problem)); })
      .finally(() => { if (alive) setLoading(false); });
    return () => { alive = false; };
  }, [view, version]);

  const engines = status?.engines_configured;
  return <>
    <div className="page-heading"><div><h1>E-posta güvenliği</h1><p>Laboratuvar geçidi: gelen postalar teslimden önce taranır; şüpheli veya eksik incelenen postalar alıcı bazında karantinada bekler.</p></div><div className="page-actions"><button className="button button-secondary" disabled={loading} onClick={() => setVersion((value) => value + 1)}><RefreshCw size={16} className={loading ? 'spin' : ''} />Yenile</button></div></div>
    {error && <ErrorNotice message={error} retry={() => setVersion((value) => value + 1)} />}
    <div className="stat-grid email-stats">
      <article className="card stat-card"><span>Karantinada</span><strong>{status ? status.recipients.quarantined ?? 0 : '—'}</strong></article>
      <article className="card stat-card"><span>Teslim edildi</span><strong>{status ? status.recipients.delivered ?? 0 : '—'}</strong></article>
      <article className="card stat-card"><span>Teslim belirsiz veya başarısız</span><strong>{status ? (status.recipients.delivery_uncertain ?? 0) + (status.recipients.delivery_failed ?? 0) : '—'}</strong></article>
      <article className="card stat-card"><span>Tarama motorları</span><strong className="engine-list">{engines ? ([['Rspamd', engines.rspamd], ['ClamAV', engines.clamav], ['PhishCatch', engines.phishcatch]] as const).map(([name, ok]) => <span key={name} className={ok ? 'training-allowed' : 'cell-muted'}>{name}{ok ? '' : ' (yok)'}</span>) : '—'}</strong></article>
    </div>
    <section className="card">
      <div className="table-toolbar" role="tablist" aria-label="Posta görünümü">{views.map((item) => <button key={item.id} role="tab" aria-selected={view === item.id} className={`button ${view === item.id ? 'button-primary' : 'button-secondary'}`} onClick={() => setView(item.id)}>{item.label}</button>)}</div>
      {loading && !messages ? <Loading /> : messages === null ? <div className="card-inline-note">Posta kayıtları alınamadı.</div> : messages.length ? <div className="table-scroll"><table className="data-table email-table"><thead><tr><th>Alındı</th><th>Gönderen</th><th>Konu</th><th>Karar</th><th>Alıcılar</th><th><span className="sr-only">İncele</span></th></tr></thead><tbody>{messages.map((message) => <tr key={message.id}>
        <td data-label="Alındı"><span className="cell-muted">{formatDate(message.received_at, true)}</span></td>
        <td data-label="Gönderen"><span>{message.header_from || message.envelope_from || '(boş gönderen)'}</span></td>
        <td data-label="Konu"><span>{message.subject || '(konu yok)'}</span></td>
        <td data-label="Karar"><VerdictBadge verdict={message.verdict} /></td>
        <td data-label="Alıcılar"><span className="cell-muted">{recipientSummary(message.recipient_states)}</span></td>
        <td className="row-action"><button className="text-button" onClick={() => setSelected(message.id)} aria-label={`${message.subject || 'Konusuz posta'} ayrıntısını aç`}>İncele</button></td>
      </tr>)}</tbody></table></div> : <EmptyState title="Bu görünümde posta yok" description={view === 'attention' ? 'Karantinada veya teslimi belirsiz posta bulunmuyor.' : 'Seçili görünüm için kayıt bulunamadı.'} />}
    </section>
    <div className="subtle-note"><p>Posta gövdesi ve ekler panelde açılmaz; yalnız tarama bulguları gösterilir. Bir alıcıya teslim onayı, yalnız o alıcı ve incelenen içerik için geçerlidir.</p></div>
    {selected && <MessageModal id={selected} canRelease={canRelease} onClose={() => setSelected(null)} onChanged={() => setVersion((value) => value + 1)} />}
  </>;
}

function MessageModal({ id, canRelease, onClose, onChanged }: { id: string; canRelease: boolean; onClose: () => void; onChanged: () => void }) {
  const [detail, setDetail] = useState<EmailDetail | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [releasing, setReleasing] = useState<EmailRecipient | null>(null);
  const [version, setVersion] = useState(0);

  useEffect(() => {
    let alive = true;
    apiRequest<EmailDetail>(`${API}/messages/${encodeURIComponent(id)}`)
      .then((value) => { if (alive) { setDetail(value); setError(null); } })
      .catch((problem: unknown) => { if (alive) setError(errorText(problem)); });
    return () => { alive = false; };
  }, [id, version]);

  const analysis = detail?.analysis ?? {};
  const rspamd = analysis.engines?.rspamd;
  const clamav = analysis.engines?.clamav;
  const urlResults = analysis.engines?.phishcatch?.urls ?? [];
  return <Modal title={detail?.subject || 'Posta ayrıntısı'} subtitle={detail ? `${detail.header_from || detail.envelope_from} · ${formatDate(detail.received_at, true)}` : undefined} onClose={onClose} wide>
    {error && <ErrorNotice message={error} retry={() => setVersion((value) => value + 1)} />}
    {!detail && !error ? <Loading /> : detail && <div className="email-detail">
      <div className="detail-grid">
        <div className="detail-item"><span>Karar</span><VerdictBadge verdict={detail.verdict} /></div>
        <div className="detail-item"><span>Zarf göndereni</span><strong>{detail.envelope_from || '(boş)'}</strong></div>
        <div className="detail-item"><span>Bağlanan istemci</span><strong>{detail.client_address || 'Bilinmiyor'}{detail.client_helo ? ` (${detail.client_helo})` : ''}</strong></div>
        <div className="detail-item"><span>Boyut</span><strong>{sizeText(detail.size_bytes)}</strong></div>
        <div className="detail-item"><span>Politika</span><strong>{detail.policy_version ?? 'Tarama tamamlanmadı'}</strong></div>
        <div className="detail-item"><span>İçerik özeti (SHA-256)</span><code className="hash">{detail.content_sha256}</code></div>
      </div>
      <h3>Bulgular</h3>
      {(analysis.findings ?? []).length ? <ul className="finding-list">{(analysis.findings ?? []).map((finding, index) => <li key={`${finding.code}-${index}`}><span className={`role-badge severity-${finding.severity}`}>{severityLabels[finding.severity]}</span><strong>{findingLabels[finding.code] ?? finding.code}</strong>{finding.detail && <small>{finding.detail}</small>}</li>)}</ul> : <p className="cell-muted">{detail.verdict ? 'Bulgu yok; gerekli bütün denetimler tamamlandı.' : 'Tarama henüz tamamlanmadı.'}</p>}
      <h3>Kimlik doğrulama ve motorlar</h3>
      <div className="detail-grid">
        <div className="detail-item"><span>Rspamd</span><strong>{rspamd?.action ? `${rspamd.action} · puan ${rspamd.score ?? '—'}` : 'Sonuç yok'}</strong></div>
        <div className="detail-item"><span>SPF/DKIM/DMARC</span><strong>{rspamd?.authentication?.length ? rspamd.authentication.join(', ') : 'Sonuç yok'}</strong></div>
        <div className="detail-item"><span>ClamAV</span><strong>{clamav?.result === 'found' ? `Bulundu: ${clamav.signature ?? ''}` : clamav?.result === 'no_detection' ? 'Tespit yok (tek başına temiz kanıtı değildir)' : 'Sonuç yok'}</strong></div>
      </div>
      {urlResults.length > 0 && <><h3>Bağlantılar</h3><ul className="finding-list">{urlResults.map((item) => <li key={item.url}><span className={`role-badge severity-${item.verdict === 'malicious' ? 'malicious' : item.verdict === 'clean' ? 'info' : 'suspicious'}`}>{{ clean: 'Temiz', malicious: 'Zararlı', unknown: 'Belirsiz', error: 'Denetlenemedi' }[item.verdict]}</span><code className="url-text">{item.url}</code></li>)}</ul></>}
      {(analysis.attachments ?? []).length > 0 && <><h3>Ekler</h3><div className="table-scroll"><table className="data-table"><thead><tr><th>Dosya</th><th>Bildirilen tür</th><th>Algılanan tür</th><th>Boyut</th></tr></thead><tbody>{(analysis.attachments ?? []).map((item) => <tr key={item.sha256 + item.filename}><td data-label="Dosya">{item.filename || '(adsız)'}</td><td data-label="Bildirilen tür"><span className="cell-muted">{item.declared_type}</span></td><td data-label="Algılanan tür">{item.detected_type}</td><td data-label="Boyut">{sizeText(item.size)}</td></tr>)}</tbody></table></div></>}
      <h3>Alıcılar</h3>
      <div className="table-scroll"><table className="data-table"><thead><tr><th>Alıcı</th><th>Durum</th><th>Not</th><th><span className="sr-only">İşlem</span></th></tr></thead><tbody>{detail.recipients.map((recipient) => <tr key={recipient.id}>
        <td data-label="Alıcı">{recipient.address}</td>
        <td data-label="Durum"><span className="role-badge">{recipientLabels[recipient.state]}</span></td>
        <td data-label="Not"><span className="cell-muted">{recipient.release_reason ? `Gerekçe: ${recipient.release_reason}` : recipient.delivery_error ? `Hata: ${recipient.delivery_error}` : recipient.delivered_at ? formatDate(recipient.delivered_at, true) : '—'}</span></td>
        <td className="row-action">{canRelease && recipient.state === 'quarantined' && <button className="text-button" onClick={() => setReleasing(recipient)}>Teslim et</button>}</td>
      </tr>)}</tbody></table></div>
      {releasing && <ReleaseForm detail={detail} recipient={releasing} onCancel={() => setReleasing(null)} onDone={() => { setReleasing(null); setVersion((value) => value + 1); onChanged(); }} />}
    </div>}
  </Modal>;
}

function ReleaseForm({ detail, recipient, onCancel, onDone }: { detail: EmailDetail; recipient: EmailRecipient; onCancel: () => void; onDone: () => void }) {
  const [reason, setReason] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ready = reason.trim().length >= 10;
  async function submit(event: FormEvent) {
    event.preventDefault();
    if (!ready) return;
    setBusy(true); setError(null);
    try {
      await apiRequest(`${API}/messages/${encodeURIComponent(detail.id)}/recipients/${encodeURIComponent(recipient.id)}/release`, {
        method: 'POST', body: { reason: reason.trim(), content_sha256: detail.content_sha256 },
      });
      onDone();
    } catch (problem) { setError(errorText(problem)); } finally { setBusy(false); }
  }
  return <form className="release-form card" onSubmit={(event) => void submit(event)}>
    <h3><MailCheck size={17} /> {recipient.address} için teslim onayı</h3>
    <p className="cell-muted">Onay yalnız bu alıcı ve bu içerik özeti için geçerlidir. Diğer alıcılar karantinada kalır. Karar: <strong>{detail.verdict ? verdictLabels[detail.verdict] : 'Taranıyor'}</strong>.</p>
    {error && <ErrorNotice message={error} />}
    <label htmlFor="release-reason">Gerekçe (en az 10 karakter)</label>
    <textarea id="release-reason" value={reason} maxLength={500} rows={3} onChange={(event) => setReason(event.target.value)} />
    <div className="modal-actions"><button type="button" className="button button-secondary" onClick={onCancel} disabled={busy}>Vazgeç</button><button type="submit" className="button button-primary" disabled={!ready || busy}>Teslimi onayla</button></div>
  </form>;
}
