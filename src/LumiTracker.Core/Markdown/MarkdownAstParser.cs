using System.Globalization;
using System.Text;
using System.Text.RegularExpressions;

namespace LumiTracker.Core.Markdown;

public static class MarkdownAstParser
{
    private const int MaxNestingDepth = 8;

    private static readonly Regex LanguageSeparatorRegex
        = new(@"(?m)^----------[ \t]*$", RegexOptions.Compiled);

    private static readonly Regex HeadingRegex
        = new(@"^ {0,3}(#{1,6})(?:[ \t]+(.*))?$", RegexOptions.Compiled);

    private static readonly Regex FenceOpenRegex
        = new(@"^ {0,3}(`{3,}|~{3,})(.*)$", RegexOptions.Compiled);

    private static readonly Regex BlockquoteRegex
        = new(@"^ {0,3}> ?(.*)$", RegexOptions.Compiled);

    private static readonly Regex TableDelimiterCellRegex
        = new(@"^:?-{1,}:?$", RegexOptions.Compiled);

    public static string SelectLanguageSection(string? body, int oneBasedLanguageIndex, int expectedSectionCount)
    {
        if (string.IsNullOrEmpty(body))
        {
            return string.Empty;
        }

        string normalized = NormalizeLineEndings(body);
        string[] sections = LanguageSeparatorRegex.Split(normalized);
        if (sections.Length == expectedSectionCount &&
            oneBasedLanguageIndex >= 1 &&
            oneBasedLanguageIndex <= sections.Length)
        {
            return sections[oneBasedLanguageIndex - 1].TrimStart();
        }

        return normalized;
    }

    public static MarkdownDocument Parse(string? markdown)
    {
        if (string.IsNullOrWhiteSpace(markdown))
        {
            return new MarkdownDocument([]);
        }

        string normalized = NormalizeLineEndings(markdown);
        string[] lines = normalized.Split('\n');
        var blocks = ParseBlocks(lines, 0, lines.Length, 0);
        return new MarkdownDocument(blocks);
    }

    public static bool TryValidateSafeHttpUrl(string? rawUrl, out string safeUrl)
    {
        safeUrl = string.Empty;
        if (string.IsNullOrWhiteSpace(rawUrl))
        {
            return false;
        }

        string trimmed = rawUrl.Trim();
        if (!Uri.TryCreate(trimmed, UriKind.Absolute, out Uri? uri))
        {
            return false;
        }

        if (!string.Equals(uri.Scheme, Uri.UriSchemeHttp, StringComparison.OrdinalIgnoreCase) &&
            !string.Equals(uri.Scheme, Uri.UriSchemeHttps, StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        if (string.IsNullOrWhiteSpace(uri.Host))
        {
            return false;
        }

        safeUrl = uri.AbsoluteUri;
        return true;
    }

    private static string NormalizeLineEndings(string text)
    {
        return text.Replace("\r\n", "\n").Replace("\r", "\n");
    }

    private static List<MarkdownBlock> ParseBlocks(string[] lines, int start, int end, int depth)
    {
        var blocks = new List<MarkdownBlock>();
        int i = start;

        while (i < end)
        {
            string line = lines[i];
            if (string.IsNullOrWhiteSpace(line))
            {
                i++;
                continue;
            }

            if (TryParseFencedCodeBlock(lines, ref i, end, out MarkdownCodeBlock? codeBlock))
            {
                blocks.Add(codeBlock!);
                continue;
            }

            if (IsHorizontalRule(line))
            {
                blocks.Add(new MarkdownHorizontalRuleBlock());
                i++;
                continue;
            }

            if (TryParseHeading(line, out MarkdownHeadingBlock? heading))
            {
                blocks.Add(heading!);
                i++;
                continue;
            }

            if (depth < MaxNestingDepth && BlockquoteRegex.IsMatch(line))
            {
                blocks.Add(ParseBlockquote(lines, ref i, end, depth));
                continue;
            }

            if (TryParseTable(lines, ref i, end, out MarkdownTableBlock? table))
            {
                blocks.Add(table!);
                continue;
            }

            if (depth < MaxNestingDepth && TryParseListMarker(line, out int indent, out bool ordered, out _, out _))
            {
                blocks.Add(ParseList(lines, ref i, end, indent, ordered, depth));
                continue;
            }

            blocks.Add(ParseParagraph(lines, ref i, end, depth));
        }

        return blocks;
    }

    private static bool TryParseFencedCodeBlock(string[] lines, ref int index, int end, out MarkdownCodeBlock? block)
    {
        block = null;
        Match open = FenceOpenRegex.Match(lines[index]);
        if (!open.Success)
        {
            return false;
        }

        string fence = open.Groups[1].Value;
        char fenceChar = fence[0];
        int fenceLen = fence.Length;
        string info = open.Groups[2].Value.Trim();

        // CommonMark rule: backtick fence info string cannot contain backticks
        // (avoids mistaking single-line inline code like ```x``` for a fence).
        if (fenceChar == '`' && info.Contains('`'))
        {
            return false;
        }

        string language = info.Split([' ', '\t'], StringSplitOptions.RemoveEmptyEntries).FirstOrDefault() ?? string.Empty;
        var codeLines = new List<string>();
        index++;

        while (index < end)
        {
            string current = lines[index];
            if (IsClosingFence(current, fenceChar, fenceLen))
            {
                index++;
                break;
            }

            codeLines.Add(current);
            index++;
        }

        block = new MarkdownCodeBlock(language, string.Join('\n', codeLines));
        return true;
    }

    private static bool IsClosingFence(string line, char fenceChar, int minLength)
    {
        int leading = 0;
        while (leading < line.Length && leading < 3 && line[leading] == ' ')
        {
            leading++;
        }

        int count = 0;
        int pos = leading;
        while (pos < line.Length && line[pos] == fenceChar)
        {
            count++;
            pos++;
        }

        if (count < minLength)
        {
            return false;
        }

        while (pos < line.Length)
        {
            if (line[pos] != ' ' && line[pos] != '\t')
            {
                return false;
            }
            pos++;
        }

        return true;
    }

    private static bool IsHorizontalRule(string line)
    {
        int leading = 0;
        while (leading < line.Length && leading < 3 && line[leading] == ' ')
        {
            leading++;
        }

        if (leading >= line.Length)
        {
            return false;
        }

        char marker = line[leading];
        if (marker != '-' && marker != '*' && marker != '_')
        {
            return false;
        }

        int count = 0;
        for (int i = leading; i < line.Length; i++)
        {
            char c = line[i];
            if (c == marker)
            {
                count++;
            }
            else if (c != ' ' && c != '\t')
            {
                return false;
            }
        }

        return count >= 3;
    }

    private static bool TryParseHeading(string line, out MarkdownHeadingBlock? block)
    {
        block = null;
        Match match = HeadingRegex.Match(line);
        if (!match.Success)
        {
            return false;
        }

        int level = match.Groups[1].Value.Length;
        string rawText = match.Groups[2].Value.Trim();

        // Strip optional closing ATX hashes preceded by whitespace.
        int end = rawText.Length;
        while (end > 0 && rawText[end - 1] == '#')
        {
            end--;
        }

        if (end < rawText.Length && (end == 0 || rawText[end - 1] == ' ' || rawText[end - 1] == '\t'))
        {
            rawText = rawText[..end].TrimEnd();
        }

        block = new MarkdownHeadingBlock(level, ParseInlines(rawText, 0, allowLinks: true));
        return true;
    }

    private static MarkdownBlockquoteBlock ParseBlockquote(string[] lines, ref int index, int end, int depth)
    {
        var innerLines = new List<string>();
        while (index < end)
        {
            Match match = BlockquoteRegex.Match(lines[index]);
            if (!match.Success)
            {
                break;
            }

            innerLines.Add(match.Groups[1].Value);
            index++;
        }

        string[] nested = innerLines.ToArray();
        var blocks = ParseBlocks(nested, 0, nested.Length, depth + 1);
        return new MarkdownBlockquoteBlock(blocks);
    }

    private static bool TryParseTable(string[] lines, ref int index, int end, out MarkdownTableBlock? block)
    {
        block = null;
        if (index + 1 >= end)
        {
            return false;
        }

        string headerLine = lines[index];
        string delimiterLine = lines[index + 1];
        if (!headerLine.Contains('|') || !delimiterLine.Contains('|'))
        {
            return false;
        }

        List<string> rawHeaders = SplitTableRow(headerLine);
        List<string> rawDelimiters = SplitTableRow(delimiterLine);
        if (rawHeaders.Count == 0 || rawHeaders.Count != rawDelimiters.Count)
        {
            return false;
        }

        var alignments = new List<EMarkdownTableAlignment>(rawDelimiters.Count);
        foreach (string rawCell in rawDelimiters)
        {
            string cell = rawCell.Trim();
            if (!TableDelimiterCellRegex.IsMatch(cell))
            {
                return false;
            }

            bool leftColon = cell.StartsWith(':');
            bool rightColon = cell.EndsWith(':');
            if (leftColon && rightColon)
            {
                alignments.Add(EMarkdownTableAlignment.Center);
            }
            else if (rightColon)
            {
                alignments.Add(EMarkdownTableAlignment.Right);
            }
            else
            {
                alignments.Add(EMarkdownTableAlignment.Left);
            }
        }

        int colCount = rawHeaders.Count;
        var headers = new List<IReadOnlyList<MarkdownInline>>(colCount);
        foreach (string h in rawHeaders)
        {
            headers.Add(ParseInlines(h.Trim(), 0, allowLinks: true));
        }

        var rows = new List<IReadOnlyList<IReadOnlyList<MarkdownInline>>>();
        index += 2;
        while (index < end)
        {
            string rowLine = lines[index];
            if (string.IsNullOrWhiteSpace(rowLine) || !rowLine.Contains('|'))
            {
                break;
            }

            if (IsHorizontalRule(rowLine) ||
                HeadingRegex.IsMatch(rowLine) ||
                BlockquoteRegex.IsMatch(rowLine) ||
                FenceOpenRegex.IsMatch(rowLine) ||
                TryParseListMarker(rowLine, out _, out _, out _, out _))
            {
                break;
            }

            List<string> rawCells = SplitTableRow(rowLine);
            var parsedRow = new List<IReadOnlyList<MarkdownInline>>(colCount);
            for (int c = 0; c < colCount; c++)
            {
                string cellText = c < rawCells.Count ? rawCells[c].Trim() : string.Empty;
                parsedRow.Add(ParseInlines(cellText, 0, allowLinks: true));
            }

            rows.Add(parsedRow);
            index++;
        }

        block = new MarkdownTableBlock(alignments, headers, rows);
        return true;
    }

    private static List<string> SplitTableRow(string line)
    {
        string trimmed = line.Trim();
        int start = trimmed.StartsWith('|') ? 1 : 0;
        int end = trimmed.Length;
        if (end > start && trimmed[end - 1] == '|' && !IsEscaped(trimmed, end - 1))
        {
            end--;
        }

        var cells = new List<string>();
        var current = new StringBuilder();
        int i = start;
        while (i < end)
        {
            char c = trimmed[i];

            // Keep pipes inside inline code spans within the same cell.
            if (c == '`')
            {
                int tickCount = CountConsecutive(trimmed, i, '`');
                int closeIdx = FindClosingBackticks(trimmed, i + tickCount, tickCount, end);
                if (closeIdx >= 0)
                {
                    string span = trimmed.Substring(i, closeIdx + tickCount - i);
                    current.Append(span.Replace(@"\|", "|"));
                    i = closeIdx + tickCount;
                    continue;
                }
            }

            if (c == '\\' && i + 1 < end && trimmed[i + 1] == '|')
            {
                current.Append('|');
                i += 2;
                continue;
            }

            if (c == '|')
            {
                cells.Add(current.ToString());
                current.Clear();
                i++;
                continue;
            }

            current.Append(c);
            i++;
        }

        cells.Add(current.ToString());
        return cells;
    }

    private static bool TryParseListMarker(
        string line,
        out int indent,
        out bool ordered,
        out int startNumber,
        out string content)
    {
        indent = 0;
        ordered = false;
        startNumber = 1;
        content = string.Empty;

        int pos = 0;
        while (pos < line.Length && (line[pos] == ' ' || line[pos] == '\t'))
        {
            indent += line[pos] == '\t' ? 4 : 1;
            pos++;
        }

        if (pos >= line.Length)
        {
            return false;
        }

        char first = line[pos];
        if ((first == '-' || first == '*' || first == '+') &&
            pos + 1 < line.Length &&
            (line[pos + 1] == ' ' || line[pos + 1] == '\t'))
        {
            content = line[(pos + 2)..].Trim();
            return true;
        }

        if (char.IsAsciiDigit(first))
        {
            int digitStart = pos;
            while (pos < line.Length && char.IsAsciiDigit(line[pos]) && pos - digitStart < 9)
            {
                pos++;
            }

            if (pos > digitStart &&
                pos + 1 < line.Length &&
                (line[pos] == '.' || line[pos] == ')') &&
                (line[pos + 1] == ' ' || line[pos + 1] == '\t') &&
                int.TryParse(line[digitStart..pos], NumberStyles.None, CultureInfo.InvariantCulture, out int parsedNum))
            {
                ordered = true;
                startNumber = parsedNum;
                content = line[(pos + 2)..].Trim();
                return true;
            }
        }

        return false;
    }

    private static MarkdownListBlock ParseList(
        string[] lines,
        ref int index,
        int end,
        int baseIndent,
        bool baseOrdered,
        int depth)
    {
        var items = new List<MarkdownListItem>();
        int startNumber = 1;
        bool hasStartNumber = false;

        while (index < end)
        {
            if (string.IsNullOrWhiteSpace(lines[index]))
            {
                int look = index;
                while (look < end && string.IsNullOrWhiteSpace(lines[look]))
                {
                    look++;
                }

                if (look < end &&
                    !IsHorizontalRule(lines[look]) &&
                    TryParseListMarker(lines[look], out int nextIndent, out bool nextOrdered, out _, out _) &&
                    nextIndent == baseIndent &&
                    nextOrdered == baseOrdered)
                {
                    index = look;
                    continue;
                }

                break;
            }

            if (IsHorizontalRule(lines[index]))
            {
                break;
            }

            if (!TryParseListMarker(lines[index], out int indent, out bool ordered, out int itemNum, out string content))
            {
                break;
            }

            if (indent < baseIndent)
            {
                break;
            }

            if (indent > baseIndent)
            {
                if (items.Count == 0 || depth + 1 >= MaxNestingDepth)
                {
                    break;
                }

                MarkdownListBlock subList = ParseList(lines, ref index, end, indent, ordered, depth + 1);
                MarkdownListItem prev = items[^1];
                var updated = new List<MarkdownBlock>(prev.Blocks) { subList };
                items[^1] = new MarkdownListItem(updated);
                continue;
            }

            if (ordered != baseOrdered)
            {
                break;
            }

            if (!hasStartNumber)
            {
                startNumber = itemNum;
                hasStartNumber = true;
            }

            var itemInlines = new List<MarkdownInline>(ParseInlines(content, 0, allowLinks: true));
            index++;

            // Append indented continuation lines belonging to this list item.
            while (index < end)
            {
                string next = lines[index];
                if (string.IsNullOrWhiteSpace(next))
                {
                    break;
                }

                int nextSpaces = CountLeadingSpaces(next);
                if (nextSpaces < baseIndent + 2)
                {
                    break;
                }

                if (IsHorizontalRule(next) ||
                    HeadingRegex.IsMatch(next) ||
                    FenceOpenRegex.IsMatch(next) ||
                    BlockquoteRegex.IsMatch(next) ||
                    TryParseListMarker(next, out _, out _, out _, out _))
                {
                    break;
                }

                itemInlines.Add(new MarkdownLineBreakInline());
                itemInlines.AddRange(ParseInlines(next.Trim(), 0, allowLinks: true));
                index++;
            }

            items.Add(new MarkdownListItem([new MarkdownParagraphBlock(itemInlines)]));
        }

        return new MarkdownListBlock(baseOrdered, startNumber, items);
    }

    private static MarkdownParagraphBlock ParseParagraph(string[] lines, ref int index, int end, int depth)
    {
        var inlines = new List<MarkdownInline>();
        bool first = true;

        while (index < end)
        {
            string line = lines[index];
            if (string.IsNullOrWhiteSpace(line))
            {
                break;
            }

            if (!first && StartsNewBlock(lines, index, end, depth))
            {
                break;
            }

            if (!first)
            {
                inlines.Add(new MarkdownLineBreakInline());
            }

            inlines.AddRange(ParseInlines(line.TrimEnd(), 0, allowLinks: true));
            first = false;
            index++;
        }

        return new MarkdownParagraphBlock(MergeAdjacentText(inlines));
    }

    private static bool StartsNewBlock(string[] lines, int index, int end, int depth)
    {
        string line = lines[index];
        if (IsHorizontalRule(line) || HeadingRegex.IsMatch(line))
        {
            return true;
        }

        Match fence = FenceOpenRegex.Match(line);
        if (fence.Success && !(fence.Groups[1].Value[0] == '`' && fence.Groups[2].Value.Contains('`')))
        {
            return true;
        }

        if (depth < MaxNestingDepth && BlockquoteRegex.IsMatch(line))
        {
            return true;
        }

        if (depth < MaxNestingDepth && TryParseListMarker(line, out _, out _, out _, out _))
        {
            return true;
        }

        if (index + 1 < end && line.Contains('|') && lines[index + 1].Contains('|'))
        {
            List<string> headers = SplitTableRow(line);
            List<string> delims = SplitTableRow(lines[index + 1]);
            if (headers.Count > 0 &&
                headers.Count == delims.Count &&
                delims.All(d => TableDelimiterCellRegex.IsMatch(d.Trim())))
            {
                return true;
            }
        }

        return false;
    }

    private static List<MarkdownInline> ParseInlines(string text, int depth, bool allowLinks)
    {
        var nodes = new List<MarkdownInline>();
        if (string.IsNullOrEmpty(text))
        {
            return nodes;
        }

        if (depth >= MaxNestingDepth)
        {
            nodes.Add(new MarkdownTextInline(text));
            return nodes;
        }

        var textBuffer = new StringBuilder();
        int i = 0;

        void FlushText()
        {
            if (textBuffer.Length > 0)
            {
                nodes.Add(new MarkdownTextInline(textBuffer.ToString()));
                textBuffer.Clear();
            }
        }

        while (i < text.Length)
        {
            char c = text[i];

            // Backslash escape for ASCII punctuation.
            if (c == '\\' && i + 1 < text.Length && IsEscapablePunctuation(text[i + 1]))
            {
                textBuffer.Append(text[i + 1]);
                i += 2;
                continue;
            }

            // Inline code span (1+ backticks).
            if (c == '`' && TryParseCodeSpan(text, i, out MarkdownCodeInline? codeInline, out int afterCode))
            {
                FlushText();
                nodes.Add(codeInline!);
                i = afterCode;
                continue;
            }

            // LumiTracker colored badge syntax: ${\color{#RRGGBB}{\textbf{...}}}$ or ${\color{#RRGGBB}{...}}$.
            if (c == '$' && TryParseColorSpan(text, i, depth, allowLinks, out MarkdownColorInline? colorInline, out int afterColor))
            {
                FlushText();
                nodes.Add(colorInline!);
                i = afterColor;
                continue;
            }

            // Markdown link: [label](url).
            if (allowLinks && c == '[' && TryParseMarkdownLink(text, i, depth, out List<MarkdownInline>? linkInlines, out int afterLink))
            {
                FlushText();
                nodes.AddRange(linkInlines!);
                i = afterLink;
                continue;
            }

            // Bare HTTP(S) auto-link.
            if (allowLinks && (c == 'h' || c == 'H') && TryParseAutoLink(text, i, out MarkdownLinkInline? autoLink, out int afterAuto))
            {
                FlushText();
                nodes.Add(autoLink!);
                i = afterAuto;
                continue;
            }

            // Emphasis and strikethrough spans.
            if ((c == '*' || c == '_' || c == '~') &&
                TryParseEmphasisOrStrike(text, i, depth, allowLinks, out MarkdownInline? styledInline, out int afterStyled))
            {
                FlushText();
                nodes.Add(styledInline!);
                i = afterStyled;
                continue;
            }

            textBuffer.Append(c);
            i++;
        }

        FlushText();
        return MergeAdjacentText(nodes);
    }

    private static bool TryParseCodeSpan(string text, int start, out MarkdownCodeInline? inline, out int nextIndex)
    {
        inline = null;
        nextIndex = start;

        int tickCount = CountConsecutive(text, start, '`');
        int closeIdx = FindClosingBackticks(text, start + tickCount, tickCount, text.Length);
        if (closeIdx < 0)
        {
            return false;
        }

        string inner = text.Substring(start + tickCount, closeIdx - (start + tickCount));
        if (inner.Length >= 2 &&
            inner.StartsWith(' ') &&
            inner.EndsWith(' ') &&
            !string.IsNullOrWhiteSpace(inner))
        {
            inner = inner[1..^1];
        }

        inline = new MarkdownCodeInline(inner);
        nextIndex = closeIdx + tickCount;
        return true;
    }

    private static bool TryParseColorSpan(
        string text,
        int start,
        int depth,
        bool allowLinks,
        out MarkdownColorInline? inline,
        out int nextIndex)
    {
        inline = null;
        nextIndex = start;

        const string prefix = @"${\color{";
        if (!text.AsSpan(start).StartsWith(prefix, StringComparison.Ordinal))
        {
            return false;
        }

        int colorStart = start + prefix.Length;
        if (colorStart + 9 >= text.Length || text[colorStart] != '#')
        {
            return false;
        }

        for (int k = 1; k <= 6; k++)
        {
            if (!Uri.IsHexDigit(text[colorStart + k]))
            {
                return false;
            }
        }

        if (text[colorStart + 7] != '}' || text[colorStart + 8] != '{')
        {
            return false;
        }

        string hexColor = text.Substring(colorStart, 7);
        int bodyStart = colorStart + 9;
        bool isBold = false;
        int innerStart = bodyStart;

        const string boldPrefix = @"\textbf{";
        if (text.AsSpan(bodyStart).StartsWith(boldPrefix, StringComparison.Ordinal))
        {
            isBold = true;
            innerStart = bodyStart + boldPrefix.Length;
        }

        int innerEnd = FindMatchingBrace(text, innerStart);
        if (innerEnd < 0)
        {
            return false;
        }

        int afterInner = innerEnd + 1;
        if (isBold)
        {
            // Close the outer {\textbf{...}} group.
            if (afterInner >= text.Length || text[afterInner] != '}')
            {
                return false;
            }
            afterInner++;
        }

        // Expect closing '}$'.
        if (afterInner + 1 >= text.Length || text[afterInner] != '}' || text[afterInner + 1] != '$')
        {
            return false;
        }

        string innerText = text.Substring(innerStart, innerEnd - innerStart);
        inline = new MarkdownColorInline(hexColor, isBold, ParseInlines(innerText, depth + 1, allowLinks));
        nextIndex = afterInner + 2;
        return true;
    }

    private static bool TryParseMarkdownLink(
        string text,
        int start,
        int depth,
        out List<MarkdownInline>? result,
        out int nextIndex)
    {
        result = null;
        nextIndex = start;

        int closeBracket = FindClosingBracket(text, start + 1);
        if (closeBracket < 0 || closeBracket + 1 >= text.Length || text[closeBracket + 1] != '(')
        {
            return false;
        }

        int urlStart = closeBracket + 2;
        int closeParen = FindClosingParen(text, urlStart);
        if (closeParen < 0)
        {
            return false;
        }

        string labelText = text.Substring(start + 1, closeBracket - (start + 1));
        string rawUrl = text.Substring(urlStart, closeParen - urlStart).Trim();
        if (rawUrl.Length >= 2 && rawUrl.StartsWith('<') && rawUrl.EndsWith('>'))
        {
            rawUrl = rawUrl[1..^1].Trim();
        }

        List<MarkdownInline> labelInlines = ParseInlines(labelText, depth + 1, allowLinks: false);
        if (labelInlines.Count == 0)
        {
            labelInlines.Add(new MarkdownTextInline(labelText));
        }

        if (TryValidateSafeHttpUrl(rawUrl, out string safeUrl))
        {
            result = [new MarkdownLinkInline(safeUrl, labelInlines)];
        }
        else
        {
            // Degrade unsafe or malformed link targets to plain label text.
            result = labelInlines;
        }

        nextIndex = closeParen + 1;
        return true;
    }

    private static bool TryParseAutoLink(
        string text,
        int start,
        out MarkdownLinkInline? link,
        out int nextIndex)
    {
        link = null;
        nextIndex = start;

        if (!text.AsSpan(start).StartsWith("https://", StringComparison.OrdinalIgnoreCase) &&
            !text.AsSpan(start).StartsWith("http://", StringComparison.OrdinalIgnoreCase))
        {
            return false;
        }

        if (start > 0 && char.IsAsciiLetterOrDigit(text[start - 1]))
        {
            return false;
        }

        int end = start;
        while (end < text.Length)
        {
            char c = text[end];
            if (char.IsWhiteSpace(c) || c > 0x7E || c == '<' || c == '>' || c == '"' || c == '\'')
            {
                break;
            }
            end++;
        }

        // Trim trailing punctuation and unbalanced closing brackets.
        while (end > start)
        {
            char last = text[end - 1];
            if (last is '.' or ',' or ';' or ':' or '!' or '?')
            {
                end--;
                continue;
            }

            if (last == ')' && CountChar(text, start, end, ')') > CountChar(text, start, end, '('))
            {
                end--;
                continue;
            }

            if (last == ']' && CountChar(text, start, end, ']') > CountChar(text, start, end, '['))
            {
                end--;
                continue;
            }

            break;
        }

        string candidate = text.Substring(start, end - start);
        if (!TryValidateSafeHttpUrl(candidate, out string safeUrl))
        {
            return false;
        }

        link = new MarkdownLinkInline(safeUrl, [new MarkdownTextInline(candidate)]);
        nextIndex = end;
        return true;
    }

    private static bool TryParseEmphasisOrStrike(
        string text,
        int start,
        int depth,
        bool allowLinks,
        out MarkdownInline? inline,
        out int nextIndex)
    {
        inline = null;
        nextIndex = start;
        char marker = text[start];

        if (marker == '~')
        {
            if (start + 1 >= text.Length || text[start + 1] != '~')
            {
                return false;
            }

            if (TryFindDelimitedSpan(text, start, "~~", requireWordBoundary: false, out string inner, out int after))
            {
                inline = new MarkdownStrikethroughInline(ParseInlines(inner, depth + 1, allowLinks));
                nextIndex = after;
                return true;
            }

            return false;
        }

        int runLen = CountConsecutive(text, start, marker);
        bool wordBoundary = marker == '_';

        if (runLen == 3)
        {
            string delim = new(marker, 3);
            if (TryFindDelimitedSpan(text, start, delim, wordBoundary, out string inner, out int after))
            {
                var italic = new MarkdownItalicInline(ParseInlines(inner, depth + 1, allowLinks));
                inline = new MarkdownBoldInline([italic]);
                nextIndex = after;
                return true;
            }
        }

        if (runLen >= 2)
        {
            string delim = new(marker, 2);
            if (TryFindDelimitedSpan(text, start, delim, wordBoundary, out string inner, out int after))
            {
                inline = new MarkdownBoldInline(ParseInlines(inner, depth + 1, allowLinks));
                nextIndex = after;
                return true;
            }
        }

        if (runLen == 1)
        {
            string delim = marker.ToString();
            if (TryFindDelimitedSpan(text, start, delim, wordBoundary, out string inner, out int after))
            {
                inline = new MarkdownItalicInline(ParseInlines(inner, depth + 1, allowLinks));
                nextIndex = after;
                return true;
            }
        }

        return false;
    }

    private static bool TryFindDelimitedSpan(
        string text,
        int start,
        string delimiter,
        bool requireWordBoundary,
        out string inner,
        out int nextIndex)
    {
        inner = string.Empty;
        nextIndex = start;
        int dLen = delimiter.Length;
        char dChar = delimiter[0];

        if (requireWordBoundary && start > 0 && IsWordChar(text[start - 1]))
        {
            return false;
        }

        int contentStart = start + dLen;
        if (contentStart >= text.Length || char.IsWhiteSpace(text[contentStart]))
        {
            return false;
        }

        int i = contentStart;
        while (i <= text.Length - dLen)
        {
            char c = text[i];

            if (c == '\\' && i + 1 < text.Length)
            {
                i += 2;
                continue;
            }

            if (c == '`')
            {
                int ticks = CountConsecutive(text, i, '`');
                int closeTick = FindClosingBackticks(text, i + ticks, ticks, text.Length);
                if (closeTick >= 0)
                {
                    i = closeTick + ticks;
                    continue;
                }
            }

            if (c == dChar && text.AsSpan(i).StartsWith(delimiter, StringComparison.Ordinal))
            {
                // Avoid splitting a longer delimiter run when closing single '*' or '_'.
                bool partOfLongerRun = dLen == 1 &&
                    ((i > contentStart && text[i - 1] == dChar) ||
                     (i + 1 < text.Length && text[i + 1] == dChar));

                // When closing '**' on a '***' boundary (e.g. **bold *italic***),
                // leave the first '*' inside so the inner italic closes cleanly.
                if (dLen == 2 && i + 2 < text.Length && text[i + 2] == dChar)
                {
                    i++;
                    continue;
                }

                int afterClose = i + dLen;
                bool validCloser = !partOfLongerRun &&
                    i > contentStart &&
                    !char.IsWhiteSpace(text[i - 1]) &&
                    (!requireWordBoundary || afterClose >= text.Length || !IsWordChar(text[afterClose]));

                if (validCloser)
                {
                    inner = text.Substring(contentStart, i - contentStart);
                    nextIndex = afterClose;
                    return true;
                }
            }

            i++;
        }

        return false;
    }

    private static List<MarkdownInline> MergeAdjacentText(List<MarkdownInline> inlines)
    {
        if (inlines.Count <= 1)
        {
            return inlines;
        }

        var merged = new List<MarkdownInline>(inlines.Count);
        foreach (MarkdownInline node in inlines)
        {
            if (node is MarkdownTextInline currentText &&
                merged.Count > 0 &&
                merged[^1] is MarkdownTextInline prevText)
            {
                merged[^1] = new MarkdownTextInline(prevText.Text + currentText.Text);
            }
            else
            {
                merged.Add(node);
            }
        }

        return merged;
    }

    private static int CountConsecutive(string text, int start, char ch)
    {
        int count = 0;
        while (start + count < text.Length && text[start + count] == ch)
        {
            count++;
        }
        return count;
    }

    private static int CountLeadingSpaces(string line)
    {
        int count = 0;
        foreach (char c in line)
        {
            if (c == ' ')
            {
                count++;
            }
            else if (c == '\t')
            {
                count += 4;
            }
            else
            {
                break;
            }
        }
        return count;
    }

    private static int FindClosingBackticks(string text, int start, int tickCount, int end)
    {
        int i = start;
        while (i <= end - tickCount)
        {
            if (text[i] == '`')
            {
                int run = 0;
                while (i + run < end && text[i + run] == '`')
                {
                    run++;
                }

                if (run == tickCount)
                {
                    return i;
                }

                i += run;
                continue;
            }
            i++;
        }
        return -1;
    }

    private static int FindMatchingBrace(string text, int start)
    {
        int depth = 1;
        for (int i = start; i < text.Length; i++)
        {
            char c = text[i];
            if (c == '\\' && i + 1 < text.Length)
            {
                i++;
                continue;
            }

            if (c == '{')
            {
                depth++;
            }
            else if (c == '}')
            {
                depth--;
                if (depth == 0)
                {
                    return i;
                }
            }
        }
        return -1;
    }

    private static int FindClosingBracket(string text, int start)
    {
        int depth = 1;
        int i = start;
        while (i < text.Length)
        {
            char c = text[i];
            if (c == '\\' && i + 1 < text.Length)
            {
                i += 2;
                continue;
            }

            if (c == '`')
            {
                int ticks = CountConsecutive(text, i, '`');
                int close = FindClosingBackticks(text, i + ticks, ticks, text.Length);
                if (close >= 0)
                {
                    i = close + ticks;
                    continue;
                }
            }

            if (c == '[')
            {
                depth++;
            }
            else if (c == ']')
            {
                depth--;
                if (depth == 0)
                {
                    return i;
                }
            }

            i++;
        }
        return -1;
    }

    private static int FindClosingParen(string text, int start)
    {
        int depth = 1;
        for (int i = start; i < text.Length; i++)
        {
            char c = text[i];
            if (c == '\\' && i + 1 < text.Length)
            {
                i++;
                continue;
            }

            if (c == '(')
            {
                depth++;
            }
            else if (c == ')')
            {
                depth--;
                if (depth == 0)
                {
                    return i;
                }
            }
        }
        return -1;
    }

    private static int CountChar(string text, int start, int end, char target)
    {
        int count = 0;
        for (int i = start; i < end; i++)
        {
            if (text[i] == target)
            {
                count++;
            }
        }
        return count;
    }

    private static bool IsEscaped(string text, int index)
    {
        int backslashes = 0;
        for (int i = index - 1; i >= 0 && text[i] == '\\'; i--)
        {
            backslashes++;
        }
        return (backslashes % 2) == 1;
    }

    private static bool IsWordChar(char c)
    {
        return char.IsLetterOrDigit(c);
    }

    private static bool IsEscapablePunctuation(char c)
    {
        return c is '\\' or '`' or '*' or '_' or '{' or '}' or '[' or ']'
            or '(' or ')' or '#' or '+' or '-' or '.' or '!' or '~' or '|' or '$' or '>';
    }
}
