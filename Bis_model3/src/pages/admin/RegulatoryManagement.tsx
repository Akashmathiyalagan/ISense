import React, { useEffect, useState } from 'react';
import { BookOpen, Plus } from 'lucide-react';
import { adminApi } from '../../services/adminApi';
import { PageHeader } from '../../components/layout/PageHeader';
import { Button } from '../../components/common/Button';
import { handleApiError } from '../../services/api';

export const RegulatoryManagement: React.FC = () => {
  const [sources, setSources] = useState<any[]>([]);
  const [schemes, setSchemes] = useState<any[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [msg, setMsg] = useState<string | null>(null);

  const [title, setTitle] = useState('');
  const [stdRef, setStdRef] = useState('');
  const [sourceUrl, setSourceUrl] = useState('');
  const [effectiveDate, setEffectiveDate] = useState('');
  const [reason, setReason] = useState('');

  const load = async () => {
    setLoading(true);
    setError(null);
    try {
      const [sRes, scRes] = await Promise.all([adminApi.getRegulatorySources(), adminApi.getRegulatorySchemes()]);
      setSources(sRes.sources);
      setSchemes(scRes.schemes);
    } catch (err) {
      setError(handleApiError(err));
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  const handleAddSource = async (e: React.FormEvent) => {
    e.preventDefault();
    setError(null);
    setMsg(null);
    try {
      await adminApi.createRegulatorySource({
        documentTitle: title,
        standardOrQcoRef: stdRef || undefined,
        officialSourceUrl: sourceUrl || undefined,
        effectiveDate: effectiveDate || undefined,
        reason,
      });
      setTitle('');
      setStdRef('');
      setSourceUrl('');
      setEffectiveDate('');
      setReason('');
      setMsg('Regulatory source added with version history.');
      await load();
    } catch (err) {
      setError(handleApiError(err));
    }
  };

  return (
    <div className="space-y-5">
      <PageHeader
        title="Regulatory Sources & Schemes"
        description="Versioned governance registry for Indian Standards, QCOs, and BIS certification schemes."
      />

      {msg && <div className="p-3 rounded-lg bg-emerald-50 border border-emerald-200 text-xs text-emerald-800">{msg}</div>}
      {error && <div role="alert" className="p-3 rounded-lg bg-rose-50 border border-rose-200 text-xs text-rose-800">{error}</div>}

      <form onSubmit={handleAddSource} className="bg-white rounded-xl border border-slate-200 p-4 grid grid-cols-1 sm:grid-cols-3 gap-2.5 text-xs">
        <input required value={title} onChange={(e) => setTitle(e.target.value)} placeholder="Source / Standard Title" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input value={stdRef} onChange={(e) => setStdRef(e.target.value)} placeholder="Standard / QCO Ref (e.g. IS 13252)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input value={sourceUrl} onChange={(e) => setSourceUrl(e.target.value)} placeholder="Official Source URL (leave blank if pending)" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input type="date" value={effectiveDate} onChange={(e) => setEffectiveDate(e.target.value)} className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <input required value={reason} onChange={(e) => setReason(e.target.value)} placeholder="Change reason" className="border border-slate-300 rounded-lg px-2.5 py-1.5" />
        <Button type="submit" size="sm" variant="primary" icon={<Plus className="w-3.5 h-3.5" />}>
          Add Regulatory Source
        </Button>
      </form>

      <div className="bg-white rounded-xl border border-slate-200 p-4 space-y-2 text-xs">
        <h3 className="font-semibold text-slate-900 flex items-center gap-1.5">
          <BookOpen className="w-4 h-4 text-blue-600" /> Configured BIS Schemes ({schemes.length})
        </h3>
        <div className="grid grid-cols-1 sm:grid-cols-2 gap-2.5">
          {schemes.map((sc) => (
            <div key={sc.id} className="p-3 rounded-lg border border-slate-200 bg-slate-50 space-y-1">
              <div className="flex justify-between font-semibold text-slate-900">
                <span>{sc.officialSchemeName || sc.name}</span>
                <span>v{sc.version} • {sc.active ? 'Active' : 'Inactive'}</span>
              </div>
              <div className="flex flex-wrap gap-1.5 text-[11px]">
                <span className="px-1.5 py-0.5 rounded bg-amber-100 text-amber-800">{sc.verificationStatus || 'PENDING_VERIFICATION'}</span>
                {sc.schemeType && <span className="px-1.5 py-0.5 rounded bg-slate-200 text-slate-700">{sc.schemeType}</span>}
                {sc.foreignPathway && <span className="px-1.5 py-0.5 rounded bg-blue-50 text-blue-700">Foreign: {sc.foreignPathway}</span>}
              </div>
              <p className="text-slate-600">{sc.airConditional}</p>
            </div>
          ))}
        </div>
      </div>

      <div className="bg-white rounded-xl border border-slate-200 overflow-hidden">
        {loading ? (
          <div className="p-6 text-xs text-slate-500">Loading regulatory sources...</div>
        ) : (
          <table className="w-full text-left text-xs text-slate-600">
            <thead className="bg-slate-50 border-b border-slate-200 text-[11px] font-semibold uppercase text-slate-700">
              <tr>
                <th className="px-4 py-3">Source ID &amp; Title</th>
                <th className="px-4 py-3">Ref</th>
                <th className="px-4 py-3">Version</th>
                <th className="px-4 py-3">Verification</th>
                <th className="px-4 py-3">Effective Date</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100">
              {sources.map((s) => (
                <tr key={s.source_id}>
                  <td className="px-4 py-3 font-semibold text-slate-900">{s.document_title} <span className="block font-normal text-slate-400">{s.source_id}</span></td>
                  <td className="px-4 py-3">{s.standard_or_qco_ref || '—'}</td>
                  <td className="px-4 py-3">v{s.version || '1.0'} ({(s.historicalVersions || []).length} prev)</td>
                  <td className="px-4 py-3 font-semibold">{s.verification_status}</td>
                  <td className="px-4 py-3">{s.effective_date || '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </div>
  );
};
