/** What a rule asks for: "Must have" or "Must not have", and the line. */
export default function RuleText({ rule }) {
    return (
        <>
            {rule.expect === 'present' ? 'Must have' : 'Must not have'}{rule.match === 'pattern' && ' a line like'}{' '}
            <code className="rounded bg-slate-100 px-1 break-all">{rule.text}</code>
        </>
    );
}
