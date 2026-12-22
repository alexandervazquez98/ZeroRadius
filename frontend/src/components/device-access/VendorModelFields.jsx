import { useState } from 'react';
import { DEVICE_CATALOG } from '../../constants/deviceCatalog';
import { Field, inputCls } from './Field';

const OTHER = '__other__';
const norm = (value) => value.trim().toLowerCase();

export const unsupportedText = (platforms) =>
    `Not supported by Automation and Credential rotation (supported: ${platforms.join(', ')})`;

/** A list of known values, plus "Other…" to type one that is not listed. */
function ListOrOther({ id, label, options, value, onChange, required, emptyText, describedBy }) {
    const listed = options.some((o) => o.value === norm(value));
    const [typing, setTyping] = useState(value !== '' && !listed);
    const other = typing || (value !== '' && !listed);
    const choose = (choice) => {
        setTyping(choice === OTHER);
        onChange(choice === OTHER ? '' : choice);
    };
    return (
        <Field id={id} label={label}>
            <select id={id} required={required} className={inputCls} aria-describedby={describedBy}
                value={other ? OTHER : norm(value)} onChange={(e) => choose(e.target.value)}>
                <option value="">{emptyText}</option>
                {options.map((o) => <option key={o.value} value={o.value}>{o.text}</option>)}
                <option value={OTHER}>Other…</option>
            </select>
            {other && (
                <input aria-label={`Other ${label.replace('Bulk ', '').toLowerCase()}`} required maxLength={32} autoComplete="off"
                    className={`${inputCls} mt-2`} value={value} onChange={(e) => onChange(e.target.value)} />
            )}
        </Field>
    );
}

/**
 * Vendor and model of a NAS, chosen from the supported ones. Choosing a vendor
 * leaves only its models. `labels` is a prefix such as "Bulk ".
 */
function VendorModelFields({ idPrefix, bulk = false, vendor, model, platforms, onChange }) {
    const known = DEVICE_CATALOG.find((v) => v.vendor === norm(vendor));
    const models = known ? known.models.map((m) => ({ ...m, vendorName: known.name }))
        : DEVICE_CATALOG.flatMap((v) => v.models.map((m) => ({ ...m, vendorName: v.name })));
    const warn = norm(model) !== '' && platforms.length > 0 && !platforms.includes(norm(model));
    const emptyText = bulk ? 'Unchanged' : 'Select…';

    const changeVendor = (next) => {
        const entry = DEVICE_CATALOG.find((v) => v.vendor === next);
        if (!entry) { onChange({ vendor: next, model }); return; }
        const keeps = entry.models.some((m) => m.model === norm(model));
        onChange({ vendor: next, model: keeps ? model : (entry.models.length === 1 ? entry.models[0].model : '') });
    };

    return (
        <>
            <ListOrOther id={`${idPrefix}-vendor`} label={bulk ? 'Bulk vendor' : 'Vendor'} required={!bulk} emptyText={emptyText}
                options={DEVICE_CATALOG.map((v) => ({ value: v.vendor, text: v.name }))}
                value={vendor} onChange={changeVendor} />
            <div>
                {/* A new vendor starts its model list again, also after typing another model. */}
                <ListOrOther key={known?.vendor || 'any'} id={`${idPrefix}-model`} label={bulk ? 'Bulk model' : 'Model'} required={!bulk} emptyText={emptyText}
                    options={models.map((m) => ({ value: m.model, text: `${m.model} (${m.vendorName} ${m.name})` }))}
                    describedBy={warn ? `${idPrefix}-model-warning` : undefined}
                    value={model} onChange={(next) => onChange({ vendor, model: next })} />
                {warn && <p id={`${idPrefix}-model-warning`} className="mt-1 text-xs text-amber-700">{unsupportedText(platforms)}</p>}
            </div>
        </>
    );
}

export default VendorModelFields;
