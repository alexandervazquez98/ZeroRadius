import AccountMarkControl from './AccountMarkControl';
import { AI_ASSISTANT_GROUP } from '../constants/aiAssistants';

/** Whether an AI assistant uses this RADIUS user (#395). Only changes what is shown. */
function AiAssistantControl({ username, onChange }) {
    return (
        <AccountMarkControl
            username={username}
            group={AI_ASSISTANT_GROUP}
            onChange={onChange}
            checking="Checking AI assistant…"
            memberText="AI assistant: its logins are in the AI Assistants tab of System Audit."
            otherText="Not an AI assistant: its logins are not shown apart as one."
            addLabel="Mark as AI assistant"
            removeLabel="Remove AI assistant mark"
            confirmAdd={{
                title: 'Mark as AI assistant',
                confirmLabel: 'Mark',
                body: <p>Mark <strong>{username}</strong> as an AI assistant? Its logins, past ones too, move to the AI Assistants tab of System Audit. What it can do on the devices does not change.</p>,
            }}
            confirmRemove={{
                title: 'Remove AI assistant mark',
                confirmLabel: 'Remove',
                body: <p>Remove the AI assistant mark from <strong>{username}</strong>? Its logins leave the AI Assistants tab. What it can do on the devices does not change.</p>,
            }}
        />
    );
}

export default AiAssistantControl;
