import { describe, expect, it } from 'vitest';
import { toPlainText, toSpokenText } from './text';

describe('text utilities', () => {
  it('strips markdown formatting and inline citation markers consistently', () => {
    const markdown = '## Murder[1]\n- **Section 302** IPC\n- Use `BNS 103(1)`[2]';
    expect(toPlainText(markdown)).toBe('Murder\n• Section 302 IPC\n• Use BNS 103(1)');
  });

  it('collapses paragraphs into a single spoken line', () => {
    const markdown = 'First sentence.\n\nSecond **point** [1].';
    expect(toSpokenText(markdown)).toBe('First sentence.. Second point .');
  });
});
