import { useEffect, useMemo, useState } from 'react';
import http from '@/http';
import type { NamedOption } from '../types';

type Kind = 'category' | 'subcategory' | 'source';
type Entry = NamedOption & { kind: Kind; private?: boolean; override?: boolean };

function apiErrorMessage(error: unknown, fallback: string): string {
  const detail = (error as { response?: { data?: { detail?: unknown } } })?.response?.data?.detail;
  return typeof detail === 'string' ? detail : fallback;
}

export default function Grade2TaxonomyManager({ revisionId, onClose, onChanged }: {
  revisionId: string;
  onClose: () => void;
  onChanged: () => void;
}) {
  const [kind, setKind] = useState<Kind>('category');
  const [categories, setCategories] = useState<NamedOption[]>([]);
  const [subcategories, setSubcategories] = useState<NamedOption[]>([]);
  const [parentId, setParentId] = useState('');
  const [selectedCategoryId, setSelectedCategoryId] = useState('');
  const [entries, setEntries] = useState<Entry[]>([]);
  const [name, setName] = useState('');
  const [editingId, setEditingId] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  useEffect(() => {
    let active = true;
    const load = async () => {
      setError('');
      try {
        const [categoryResult, subcategoryResult] = await Promise.all([
          http.get<NamedOption[]>(`/api/dataset-taxonomy/options?dataset_revision_id=${revisionId}&kind=category`),
          (kind === 'subcategory' ? parentId : kind === 'source' ? selectedCategoryId : '')
            ? http.get<NamedOption[]>(`/api/dataset-taxonomy/options?dataset_revision_id=${revisionId}&kind=subcategory&parent_id=${kind === 'source' ? selectedCategoryId : parentId}`)
            : Promise.resolve({ data: [] as NamedOption[] }),
        ]);
        if (!active) return;
        setCategories(categoryResult.data);
        setSubcategories(subcategoryResult.data);
      } catch (cause: unknown) {
        if (active) setError(apiErrorMessage(cause, 'Could not load organisation taxonomy options.'));
      }
    };
    void load();
    return () => { active = false; };
  }, [revisionId, parentId, selectedCategoryId, kind]);

  const listParentId = kind === 'subcategory' ? parentId : kind === 'source' ? parentId : '';
  const canList = kind === 'category' || Boolean(listParentId);
  useEffect(() => {
    let active = true;
    setEntries([]);
    setError('');
    if (!canList) return () => { active = false; };
    const params = new URLSearchParams({ dataset_revision_id: revisionId, kind });
    if (listParentId) params.set('parent_id', listParentId);
    http.get<Entry[]>(`/api/dataset-taxonomy/options?${params.toString()}`)
      .then(({ data }) => { if (active) setEntries(data); })
      .catch((cause: unknown) => { if (active) setError(apiErrorMessage(cause, 'Could not load taxonomy entries.')); });
    return () => { active = false; };
  }, [revisionId, kind, listParentId, canList]);

  const parentOptions = useMemo(() => kind === 'source' ? subcategories : categories, [kind, categories, subcategories]);
  const save = async () => {
    const cleanName = name.trim();
    if (!cleanName || (kind !== 'category' && !parentId)) return;
    setBusy(true);
    setError('');
    try {
      const body = { dataset_revision_id: revisionId, kind, name: cleanName, parent_id: listParentId || null };
      if (editingId) await http.patch(`/api/dataset-taxonomy/entries/${editingId}`, body);
      else await http.post('/api/dataset-taxonomy/entries', body);
      setName('');
      setEditingId('');
      onChanged();
      const params = new URLSearchParams({ dataset_revision_id: revisionId, kind });
      if (listParentId) params.set('parent_id', listParentId);
      const { data } = await http.get<Entry[]>(`/api/dataset-taxonomy/options?${params.toString()}`);
      setEntries(data);
    } catch (cause: any) {
      setError(cause?.response?.data?.detail || 'Could not save taxonomy entry.');
    } finally { setBusy(false); }
  };

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-black/40" role="dialog" aria-modal="true" aria-labelledby="grade2-taxonomy-title">
      <div className="w-full max-w-2xl rounded bg-white p-5 shadow-xl">
        <div className="mb-4 flex items-center justify-between">
          <h2 id="grade2-taxonomy-title" className="text-lg font-semibold">Manage Grade 2 names</h2>
          <button type="button" onClick={onClose} aria-label="Close">×</button>
        </div>
        <p className="mb-3 text-sm text-gray-600">Changes are private to the project owner’s organisation. Master names remain unchanged.</p>
        <div className="grid grid-cols-2 gap-3">
          <label className="text-sm">Name type
          <select className="mt-1 w-full rounded border p-2" value={kind} onChange={event => { setKind(event.target.value as Kind); setName(''); setEditingId(''); setParentId(''); setSelectedCategoryId(''); }}>
              <option value="category">Emissions category</option>
              <option value="subcategory">Sub-category</option>
              <option value="source">Emissions source</option>
            </select>
          </label>
          {kind === 'source' && <label className="text-sm">Parent category
            <select className="mt-1 w-full rounded border p-2" value={selectedCategoryId} onChange={event => { setSelectedCategoryId(event.target.value); setParentId(''); }}>
              <option value="">Select…</option>
              {categories.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
            </select>
          </label>}
          {kind !== 'category' && <label className="text-sm">{kind === 'source' ? 'Sub-category' : 'Parent category'}
            <select className="mt-1 w-full rounded border p-2" value={parentId} onChange={event => setParentId(event.target.value)}>
              <option value="">Select…</option>
              {parentOptions.map(option => <option key={option.id} value={option.id}>{option.name}</option>)}
            </select>
          </label>}
        </div>
        <div className="my-4 flex gap-2">
          <input className="min-w-0 flex-1 rounded border p-2" value={name} onChange={event => setName(event.target.value)} placeholder={editingId ? 'Rename entry' : 'Add a name'} />
          <button type="button" className="rounded bg-primary px-4 text-white disabled:opacity-50" disabled={busy || !name.trim() || (kind !== 'category' && !parentId)} onClick={() => void save()}>{busy ? 'Saving…' : editingId ? 'Save name' : 'Add name'}</button>
          {editingId && <button type="button" className="rounded border px-3" onClick={() => { setEditingId(''); setName(''); }}>Cancel</button>}
        </div>
        {error && <p role="alert" className="mb-3 text-sm text-red-700">{error}</p>}
        <div className="max-h-72 overflow-auto rounded border">
          {entries.map(entry => <div key={entry.id} className="flex items-center justify-between border-b px-3 py-2 text-sm last:border-b-0">
            <span>{entry.name}{entry.private ? <span className="ml-2 text-xs text-gray-500">Organisation</span> : <span className="ml-2 text-xs text-gray-500">Master</span>}</span>
            <button type="button" className="text-primary hover:underline" onClick={() => { setEditingId(entry.id); setName(entry.name); }}>Rename for organisation</button>
          </div>)}
          {canList && entries.length === 0 && <p className="p-3 text-sm text-gray-500">No names available.</p>}
        </div>
        <div className="mt-4 flex justify-end"><button type="button" className="rounded border px-4 py-2" onClick={onClose}>Done</button></div>
      </div>
    </div>
  );
}
