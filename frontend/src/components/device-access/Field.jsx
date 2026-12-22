export const inputCls = 'w-full border border-slate-300 rounded-lg px-3 py-2 text-sm';

export function Field({ id, label, children }) {
    return (
        <div>
            <label htmlFor={id} className="block text-sm font-medium text-slate-700 mb-1">{label}</label>
            {children}
        </div>
    );
}
