namespace LumiTracker.Core.Markdown;

public sealed record MarkdownDocument(IReadOnlyList<MarkdownBlock> Blocks);

public abstract record MarkdownBlock;

public sealed record MarkdownHeadingBlock(int Level, IReadOnlyList<MarkdownInline> Inlines) : MarkdownBlock;

public sealed record MarkdownParagraphBlock(IReadOnlyList<MarkdownInline> Inlines) : MarkdownBlock;

public sealed record MarkdownListBlock(bool Ordered, int StartNumber, IReadOnlyList<MarkdownListItem> Items) : MarkdownBlock;

public sealed record MarkdownListItem(IReadOnlyList<MarkdownBlock> Blocks);

public sealed record MarkdownBlockquoteBlock(IReadOnlyList<MarkdownBlock> Blocks) : MarkdownBlock;

public sealed record MarkdownCodeBlock(string Language, string Code) : MarkdownBlock;

public sealed record MarkdownHorizontalRuleBlock : MarkdownBlock;

public enum EMarkdownTableAlignment
{
    Left,
    Center,
    Right,
}

public sealed record MarkdownTableBlock(
    IReadOnlyList<EMarkdownTableAlignment> Alignments,
    IReadOnlyList<IReadOnlyList<MarkdownInline>> Headers,
    IReadOnlyList<IReadOnlyList<IReadOnlyList<MarkdownInline>>> Rows) : MarkdownBlock;

public abstract record MarkdownInline;

public sealed record MarkdownTextInline(string Text) : MarkdownInline;

public sealed record MarkdownLineBreakInline : MarkdownInline;

public sealed record MarkdownBoldInline(IReadOnlyList<MarkdownInline> Children) : MarkdownInline;

public sealed record MarkdownItalicInline(IReadOnlyList<MarkdownInline> Children) : MarkdownInline;

public sealed record MarkdownStrikethroughInline(IReadOnlyList<MarkdownInline> Children) : MarkdownInline;

public sealed record MarkdownCodeInline(string Code) : MarkdownInline;

public sealed record MarkdownColorInline(string HexColor, bool IsBold, IReadOnlyList<MarkdownInline> Children) : MarkdownInline;

public sealed record MarkdownLinkInline(string Url, IReadOnlyList<MarkdownInline> Label) : MarkdownInline;
