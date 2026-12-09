import type { ReactNode } from 'react';
import type { Citation, Message } from './types';
import { locationLabel } from './SourceReader';

const inlineTokens = /\x60[^\x60\n]+\x60|\*\*[^*\n]+\*\*|\*[^*\n]+\*|\[\s*S\d+(?:\s*,\s*S\d+)*\s*\]|【\s*S\d+(?:\s*,\s*S\d+)*\s*】|\\\([^\n]+?\\\)/gi;
const listItem = /^([-+*]|\d+[.)])\s+(.+)$/;
const heading = /^#{1,6}\s+(.+)$/;
const rule = /^(?:-{3,}|\*{3,}|_{3,})$/;

function formatInline(text: string, citations: Citation[], onSource: (citation: Citation, button: HTMLButtonElement) => void) {
    const result: ReactNode[] = [];
    let offset = 0;
    for (const { 0: token, index } of text.matchAll(inlineTokens)) {
        result.push(text.slice(offset, index));
        if (/^[\[【]/.test(token)) {
            const markers = token.slice(1, -1).split(',').map(marker =>
                marker.trim().toUpperCase().replace(/^S0+(?=\d)/, 'S'));
            const matches = markers.map(marker => citations.find(citation => citation.marker === marker));
            result.push(matches.every(citation => citation !== undefined)
                ? matches.map((citation, number) => <button key={index + '-' + number}
                    className="citation-ref" aria-label={'View source ' + citation.marker}
                    onClick={event => onSource(citation, event.currentTarget)}>[{citation.marker}]</button>)
                : token);
        } else if (token.startsWith('**')) {
            result.push(<strong key={index}>{formatInline(token.slice(2, -2), citations, onSource)}</strong>);
        } else if (token.startsWith('*')) {
            result.push(<em key={index}>{formatInline(token.slice(1, -1), citations, onSource)}</em>);
        } else {
            result.push(<code key={index}>{token.startsWith('\\(') ? token.slice(2, -2) : token.slice(1, -1)}</code>);
        }
        offset = index + token.length;
    }
    result.push(text.slice(offset));
    return result;
}

function cells(text: string) {
    return text.replace(/^\||\|$/g, '').split(/(?<!\\)\|/)
        .map(cell => cell.trim().replace(/\\\|/g, '|'));
}

function AnswerBody({ message, onSource }: {
    message: Message; onSource: (citation: Citation, button: HTMLButtonElement) => void;
}) {
    const lines = message.content.trim().split(/\r?\n/).map(line => line.trim());
    const inline = (text: string) => formatInline(text, message.citations ?? [], onSource);
    const table = (index: number) => {
        const next = lines[index + 1];
        return lines[index]?.includes('|') && next?.includes('|') &&
            cells(lines[index]).length === cells(next).length && cells(next).every(cell => /^:?-{3,}:?$/.test(cell));
    };
    const codeFence = '\x60\x60\x60';
    const blockStart = (line: string, index: number) =>
        !line || heading.test(line) || listItem.test(line) || rule.test(line) ||
        line.startsWith('>') || line.startsWith(codeFence) || line === '\\[' || table(index);
    const blocks: ReactNode[] = [];
    for (let i = 0; i < lines.length;) {
        const start = i;
        const line = lines[i++];
        const title = line.match(heading);
        const item = line.match(listItem);
        if (!line) continue;
        if (title) blocks.push(<h4 key={start}>{inline(title[1])}</h4>);
        else if (rule.test(line)) blocks.push(<hr key={start} />);
        else if (table(start)) {
            const headers = cells(line);
            const rows = [];
            i++;
            while (lines[i]?.includes('|') && cells(lines[i]).length === headers.length) rows.push(cells(lines[i++]));
            blocks.push(<div key={start} className="answer-table" tabIndex={0} role="region" aria-label="Answer table">
                <table><thead><tr>{headers.map((cell, index) => <th key={index} scope="col">{inline(cell)}</th>)}</tr></thead>
                    <tbody>{rows.map((row, index) => <tr key={index}>
                        {row.map((cell, index) => <td key={index}>{inline(cell)}</td>)}</tr>)}</tbody>
                </table>
            </div>);
        } else if (item) {
            const ordered = /^\d/.test(item[1]);
            const items = [item[2]];
            let next;
            while ((next = lines[i]?.match(listItem)) && /^\d/.test(next[1]) === ordered) {
                items.push(next[2]);
                i++;
            }
            const list = items.map((entry, index) => <li key={index}>{inline(entry)}</li>);
            blocks.push(ordered ? <ol key={start} start={parseInt(item[1], 10)}>{list}</ol> : <ul key={start}>{list}</ul>);
        } else if (line.startsWith(codeFence) || line === '\\[') {
            const closing = line === '\\[' ? '\\]' : codeFence;
            const code = [];
            while (i < lines.length && !lines[i].startsWith(closing)) code.push(lines[i++]);
            if (i < lines.length) i++;
            blocks.push(<pre key={start}>{code.join('\n')}</pre>);
        } else if (line.startsWith('>')) {
            const quote = [line.slice(1).trim()];
            while (lines[i]?.startsWith('>')) quote.push(lines[i++].slice(1).trim());
            blocks.push(<blockquote key={start}>{inline(quote.join('\n'))}</blockquote>);
        } else {
            const paragraph = [line];
            while (i < lines.length && !blockStart(lines[i], i)) paragraph.push(lines[i++]);
            blocks.push(<p key={start}>{inline(paragraph.join(' '))}</p>);
        }
    }
    return <>{blocks}</>;
}

export function ChatMessage({ message, onSource }: {
    message: Message; onSource: (citation: Citation, button: HTMLButtonElement) => void;
}) {
    return <article className={'message ' + message.role}>
        <h3>{message.role === 'user' ? 'You' : 'ContractBuddy'}</h3>
        <div className="message-bubble">
            {message.role === 'user' ? message.content : <AnswerBody message={message} onSource={onSource} />}
        </div>
        {Boolean(message.citations?.length) && <div className="citations-container">
            <h4>Sources</h4>
            <div className="citation-list">{message.citations?.map(citation =>
                <button key={citation.marker} className="citation-chip" title={citation.filename}
                    onClick={event => onSource(citation, event.currentTarget)}>
                    {[citation.marker, locationLabel(citation.page, citation.page_end, citation.clause_number) || citation.filename].join(' · ')}
                </button>
            )}</div>
        </div>}
    </article>;
}
