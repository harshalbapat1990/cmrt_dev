import { useId, useMemo, useRef, useState, type ReactNode } from 'react';
import type { NamedOption } from '../types';
import { sortNamedOptions, type OptionOrder } from '@/utils/sortOptions';

export const TH = ({ children, right, normalCase }: { children: ReactNode; right?: boolean; normalCase?: boolean }) => (
  <th className={`px-3 py-2.5 text-xs font-semibold ${normalCase ? 'normal-case' : 'uppercase'} tracking-wide text-text-base whitespace-nowrap border-r border-neutral-90 last:border-r-0 ${right ? 'text-right' : 'text-left'}`}>
    {children}
  </th>
);

export const TD = ({ children, right, muted }: { children: ReactNode; right?: boolean; muted?: boolean }) => (
  <td className={`px-3 py-2 text-xs border-r border-b border-neutral-90 last:border-r-0 ${right ? 'text-right tabular-nums' : ''} ${muted ? 'text-text-base' : 'text-text-dark'}`}>
    {children}
  </td>
);

export function InlineSelect({ value, options, onChange, placeholder, disabled, optionOrder = 'alphabetical' }: {
  value: string; options: NamedOption[]; onChange: (v: string) => void; placeholder?: string; disabled?: boolean; optionOrder?: OptionOrder;
}) {
  const displayOptions = optionOrder === 'provided' ? options : sortNamedOptions(options);
  return (
    <select
      value={value}
      onChange={e => onChange(e.target.value)}
      disabled={disabled}
      className="w-full min-w-0 rounded border border-primary px-1 py-0.5 text-xs bg-white focus:outline-none"
    >
      {placeholder && <option value="">{placeholder}</option>}
      {displayOptions.map(o => <option key={o.id} value={o.id}>{o.name}</option>)}
    </select>
  );
}

export function InlineInput({ value, onChange, type, placeholder, list }: {
  value: string; onChange: (v: string) => void; type?: string; placeholder?: string; list?: string;
}) {
  return (
    <input
      type={type ?? 'text'}
      value={value}
      onChange={e => onChange(e.target.value)}
      placeholder={placeholder}
      list={list}
      className="w-full min-w-0 rounded border border-primary px-1 py-0.5 text-xs focus:outline-none"
    />
  );
}

/** Compact searchable dropdown that still permits a new free-text value. */
export function InlineSearchableInput({ value, options, onChange, placeholder, disabled, loading, error }: {
  value: string;
  options: NamedOption[];
  onChange: (v: string) => void;
  placeholder?: string;
  disabled?: boolean;
  loading?: boolean;
  error?: string;
}) {
  const [open, setOpen] = useState(false);
  const [activeIndex, setActiveIndex] = useState(-1);
  const [showAllOnOpen, setShowAllOnOpen] = useState(false);
  const inputId = useId();
  const listId = `${inputId}-options`;
  const blurTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const filteredOptions = useMemo(() => {
    const query = showAllOnOpen ? '' : value.trim().toLocaleLowerCase();
    const matches = options.filter(option => !query || option.name.toLocaleLowerCase().includes(query));
    if (!query) {
      const current = matches.find(option => option.name.trim().toLocaleLowerCase() === value.trim().toLocaleLowerCase());
      return current ? [current, ...matches.filter(option => option.id !== current.id)] : matches;
    }
    return matches;
  }, [options, value, showAllOnOpen]);

  const choose = (name: string) => {
    onChange(name);
    setOpen(false);
  };

  return (
    <div className="relative min-w-0">
      <div className="relative">
        <input
          id={inputId}
          type="text"
          value={value}
          disabled={disabled}
          placeholder={placeholder}
          role="combobox"
          aria-autocomplete="list"
          aria-expanded={open}
          aria-controls={listId}
          aria-activedescendant={open && activeIndex >= 0 ? `${listId}-option-${activeIndex}` : undefined}
          onChange={event => { onChange(event.target.value); setShowAllOnOpen(false); setActiveIndex(-1); setOpen(true); }}
          onFocus={() => { setShowAllOnOpen(true); setActiveIndex(-1); setOpen(true); }}
          onBlur={() => {
            blurTimer.current = setTimeout(() => setOpen(false), 120);
          }}
          onKeyDown={event => {
            if (event.key === 'Escape') { setOpen(false); setActiveIndex(-1); }
            if (event.key === 'ArrowDown') {
              event.preventDefault();
              setOpen(true);
              setActiveIndex(index => Math.min(index + 1, filteredOptions.length - 1));
            }
            if (event.key === 'ArrowUp') {
              event.preventDefault();
              setActiveIndex(index => Math.max(index - 1, 0));
            }
            if (event.key === 'Enter' && open && activeIndex >= 0 && filteredOptions[activeIndex]) {
              event.preventDefault();
              choose(filteredOptions[activeIndex].name);
            }
          }}
          className="w-full min-w-0 rounded border border-primary bg-white py-0.5 pl-1 pr-5 text-xs focus:outline-none disabled:bg-neutral-98 disabled:text-neutral-60"
        />
        <span aria-hidden="true" className="material-symbols-rounded pointer-events-none absolute right-0.5 top-1/2 -translate-y-1/2 text-sm text-text-base">arrow_drop_down</span>
      </div>
      {open && !disabled && (
        <div id={listId} role="listbox" className="absolute left-0 top-full z-[100] mt-0.5 max-h-48 min-w-full overflow-y-auto rounded border border-border-input bg-white py-1 shadow-lg">
          {loading && <div className="px-2 py-1.5 text-xs text-text-base">Loading options…</div>}
          {!loading && error && <div role="alert" className="px-2 py-1.5 text-xs text-red-600">{error}</div>}
          {!loading && !error && filteredOptions.map((option, index) => (
            <button
              key={option.id}
              id={`${listId}-option-${index}`}
              type="button"
              role="option"
              aria-selected={option.name.toLocaleLowerCase() === value.trim().toLocaleLowerCase()}
              onMouseDown={event => event.preventDefault()}
              onClick={() => {
                if (blurTimer.current) clearTimeout(blurTimer.current);
                choose(option.name);
              }}
              className={`block w-full cursor-pointer px-2 py-1.5 text-left text-xs text-text-dark hover:bg-neutral-98 ${index === activeIndex ? 'bg-neutral-98' : ''}`}
            >{option.name}</button>
          ))}
          {!loading && !error && value.trim() && !options.some(option => option.name.trim().toLocaleLowerCase() === value.trim().toLocaleLowerCase()) && (
            <div className="border-t border-neutral-90 px-2 py-1.5 text-xs text-text-base">New name will be added: <span className="font-medium text-text-dark">{value.trim()}</span></div>
          )}
          {!loading && !error && !value.trim() && filteredOptions.length === 0 && (
            <div className="px-2 py-1.5 text-xs text-text-base">No names available yet. Type to add one.</div>
          )}
        </div>
      )}
    </div>
  );
}

export function SaveCancelButtons({ onSave, onCancel, saving, error }: {
  onSave: () => void; onCancel: () => void; saving: boolean; error?: string;
}) {
  return (
    <div className="flex flex-col gap-0.5 items-end">
      <div className="flex gap-1">
        <button
          type="button" onClick={onSave} disabled={saving}
          className="rounded bg-primary cursor-pointer px-2 py-0.5 text-[10px] font-medium text-white disabled:opacity-40 hover:bg-primary/90"
        >{saving ? '…' : 'Save'}</button>
        <button
          type="button" onClick={onCancel}
          className="rounded border cursor-pointer border-neutral-80 bg-white px-2 py-0.5 text-[10px] font-medium text-text-base hover:bg-neutral-98"
        >Cancel</button>
      </div>
      {error && <span className="text-[10px] text-red-600 max-w-32 text-right">{error}</span>}
    </div>
  );
}
