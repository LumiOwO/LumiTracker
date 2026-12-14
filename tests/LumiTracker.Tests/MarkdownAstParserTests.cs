using LumiTracker.Core.Markdown;
using Xunit;

namespace LumiTracker.Tests;

public class MarkdownAstParserTests
{
    [Fact]
    public void Parse_NullOrWhitespace_ReturnsEmptyDocument()
    {
        Assert.Empty(MarkdownAstParser.Parse(null).Blocks);
        Assert.Empty(MarkdownAstParser.Parse("").Blocks);
        Assert.Empty(MarkdownAstParser.Parse("   \r\n\t\n  ").Blocks);
    }

    [Fact]
    public void SelectLanguageSection_SplitsOnlyExactTenHyphenLines()
    {
        string body = "中文段落\n---\n中文下段\n----------\nEnglish\n---\nMore EN\n----------\n日本語";

        string zh = MarkdownAstParser.SelectLanguageSection(body, 1, 3);
        string en = MarkdownAstParser.SelectLanguageSection(body, 2, 3);
        string ja = MarkdownAstParser.SelectLanguageSection(body, 3, 3);

        Assert.Contains("---", zh);
        Assert.StartsWith("中文段落", zh);
        Assert.StartsWith("English", en);
        Assert.Contains("More EN", en);
        Assert.Equal("日本語", ja);
    }

    [Fact]
    public void Parse_Headings_RespectLevelAndInlineFormatting()
    {
        string md = "# \\[[v1.3.14](https://github.com/LumiOwO/LumiTracker/releases/tag/v1.3.14)\\] - 2026.11.04\n"
            + "## Section **Two** ##\n"
            + "### Subheading\n"
            + "#hashtag not a heading";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        Assert.Equal(4, doc.Blocks.Count);

        var h1 = Assert.IsType<MarkdownHeadingBlock>(doc.Blocks[0]);
        Assert.Equal(1, h1.Level);
        Assert.Collection(
            h1.Inlines,
            i => Assert.Equal("[", Assert.IsType<MarkdownTextInline>(i).Text),
            i =>
            {
                var link = Assert.IsType<MarkdownLinkInline>(i);
                Assert.Equal("https://github.com/LumiOwO/LumiTracker/releases/tag/v1.3.14", link.Url);
                Assert.Equal("v1.3.14", Assert.IsType<MarkdownTextInline>(Assert.Single(link.Label)).Text);
            },
            i => Assert.Equal("] - 2026.11.04", Assert.IsType<MarkdownTextInline>(i).Text));

        var h2 = Assert.IsType<MarkdownHeadingBlock>(doc.Blocks[1]);
        Assert.Equal(2, h2.Level);
        Assert.Contains(h2.Inlines, x => x is MarkdownBoldInline);

        var h3 = Assert.IsType<MarkdownHeadingBlock>(doc.Blocks[2]);
        Assert.Equal(3, h3.Level);

        var p = Assert.IsType<MarkdownParagraphBlock>(doc.Blocks[3]);
        Assert.Equal("#hashtag not a heading", Assert.IsType<MarkdownTextInline>(Assert.Single(p.Inlines)).Text);
    }

    [Fact]
    public void Parse_HorizontalRule_NotMisparsedAsList()
    {
        string md = "Before\n\n---\n\n***\n\n- - -\n\nAfter";
        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        Assert.Equal(5, doc.Blocks.Count);
        Assert.IsType<MarkdownParagraphBlock>(doc.Blocks[0]);
        Assert.IsType<MarkdownHorizontalRuleBlock>(doc.Blocks[1]);
        Assert.IsType<MarkdownHorizontalRuleBlock>(doc.Blocks[2]);
        Assert.IsType<MarkdownHorizontalRuleBlock>(doc.Blocks[3]);
        Assert.IsType<MarkdownParagraphBlock>(doc.Blocks[4]);
    }

    [Fact]
    public void Parse_Lists_GroupItemsSupportNestingAndOrderedStart()
    {
        string md = "- Parent A\n"
            + "  - Child A1\n"
            + "  - Child A2\n"
            + "* Parent B\n"
            + "  1. Step one\n"
            + "  2. Step two\n"
            + "\n"
            + "3. Third\n"
            + "4. Fourth\n"
            + "\n"
            + "*not a list item*";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        Assert.Equal(3, doc.Blocks.Count);

        var ul = Assert.IsType<MarkdownListBlock>(doc.Blocks[0]);
        Assert.False(ul.Ordered);
        Assert.Equal(2, ul.Items.Count);
        Assert.Equal(2, ul.Items[0].Blocks.Count);
        var childUl = Assert.IsType<MarkdownListBlock>(ul.Items[0].Blocks[1]);
        Assert.False(childUl.Ordered);
        Assert.Equal(2, childUl.Items.Count);

        var childOl = Assert.IsType<MarkdownListBlock>(ul.Items[1].Blocks[1]);
        Assert.True(childOl.Ordered);
        Assert.Equal(1, childOl.StartNumber);
        Assert.Equal(2, childOl.Items.Count);

        var ol = Assert.IsType<MarkdownListBlock>(doc.Blocks[1]);
        Assert.True(ol.Ordered);
        Assert.Equal(3, ol.StartNumber);
        Assert.Equal(2, ol.Items.Count);

        var p = Assert.IsType<MarkdownParagraphBlock>(doc.Blocks[2]);
        var italic = Assert.IsType<MarkdownItalicInline>(Assert.Single(p.Inlines));
        Assert.Equal("not a list item", Assert.IsType<MarkdownTextInline>(Assert.Single(italic.Children)).Text);
    }

    [Fact]
    public void Parse_Blockquote_SupportsMultiLineAndNestedBlocks()
    {
        string md = "> Line 1 with **bold**\n"
            + "> Line 2\n"
            + ">\n"
            + "> - Quoted bullet\n"
            + "> > Nested quote";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        var quote = Assert.IsType<MarkdownBlockquoteBlock>(Assert.Single(doc.Blocks));
        Assert.Equal(3, quote.Blocks.Count);
        Assert.IsType<MarkdownParagraphBlock>(quote.Blocks[0]);
        Assert.IsType<MarkdownListBlock>(quote.Blocks[1]);
        Assert.IsType<MarkdownBlockquoteBlock>(quote.Blocks[2]);
    }

    [Fact]
    public void Parse_FencedCodeBlock_PreservesVerbatimAndAvoidsInlineFenceCollision()
    {
        string md = "```json\n"
            + "{ \"fps\": 60, \"note\": \"**not bold**\" }\n"
            + "```\n\n"
            + "```inline code``` stays inline\n\n"
            + "~~~powershell\n"
            + "Write-Host 'unclosed fence'";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        Assert.Equal(3, doc.Blocks.Count);

        var code1 = Assert.IsType<MarkdownCodeBlock>(doc.Blocks[0]);
        Assert.Equal("json", code1.Language);
        Assert.Equal("{ \"fps\": 60, \"note\": \"**not bold**\" }", code1.Code);

        var inlinePara = Assert.IsType<MarkdownParagraphBlock>(doc.Blocks[1]);
        var codeInline = Assert.IsType<MarkdownCodeInline>(inlinePara.Inlines[0]);
        Assert.Equal("inline code", codeInline.Code);

        var code2 = Assert.IsType<MarkdownCodeBlock>(doc.Blocks[2]);
        Assert.Equal("powershell", code2.Language);
        Assert.Equal("Write-Host 'unclosed fence'", code2.Code);
    }

    [Fact]
    public void Parse_Table_HandlesAlignmentsInlineFormattingEscapedPipesAndRowNormalization()
    {
        string md = "| Feature | Status | Score |\n"
            + "| :--- | :---: | ---: |\n"
            + "| **Links** | `a \\| b` | 100% |\n"
            + "| Escaped \\| Pipe | ~~old~~ |\n"
            + "| Extra | col | 95% | ignored |";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        var table = Assert.IsType<MarkdownTableBlock>(Assert.Single(doc.Blocks));
        Assert.Equal([EMarkdownTableAlignment.Left, EMarkdownTableAlignment.Center, EMarkdownTableAlignment.Right], table.Alignments);
        Assert.Equal(3, table.Headers.Count);
        Assert.Equal(3, table.Rows.Count);

        Assert.IsType<MarkdownBoldInline>(Assert.Single(table.Rows[0][0]));
        Assert.Equal("a | b", Assert.IsType<MarkdownCodeInline>(Assert.Single(table.Rows[0][1])).Code);
        Assert.Equal("Escaped | Pipe", Assert.IsType<MarkdownTextInline>(Assert.Single(table.Rows[1][0])).Text);
        Assert.IsType<MarkdownStrikethroughInline>(Assert.Single(table.Rows[1][1]));
        Assert.Empty(table.Rows[1][2]);
        Assert.Equal(3, table.Rows[2].Count);
    }

    [Fact]
    public void Parse_PipeLinesWithoutDelimiter_FallbackToParagraph()
    {
        string md = "a | b\nc | d";
        MarkdownDocument doc = MarkdownAstParser.Parse(md);

        var para = Assert.IsType<MarkdownParagraphBlock>(Assert.Single(doc.Blocks));
        Assert.Contains(para.Inlines, x => x is MarkdownLineBreakInline);
    }

    [Fact]
    public void Parse_InlineFormatting_HandlesNestingEscapesAndNonFormattingPunctuation()
    {
        string md = "**bold with *italic* and [link](https://example.com)** "
            + "**bold *italic*** "
            + "***both*** "
            + "~~strike `code`~~ "
            + "``code with ` tick`` "
            + "2 * 3 * 4 "
            + "snake_case_name "
            + @"\*escaped\*";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);
        var para = Assert.IsType<MarkdownParagraphBlock>(Assert.Single(doc.Blocks));

        var bold1 = Assert.IsType<MarkdownBoldInline>(para.Inlines[0]);
        Assert.Contains(bold1.Children, x => x is MarkdownItalicInline);
        Assert.Contains(bold1.Children, x => x is MarkdownLinkInline);

        var bold2 = Assert.IsType<MarkdownBoldInline>(para.Inlines[2]);
        Assert.Equal(2, bold2.Children.Count);
        Assert.IsType<MarkdownItalicInline>(bold2.Children[1]);

        var both = Assert.IsType<MarkdownBoldInline>(para.Inlines[4]);
        var innerItalic = Assert.IsType<MarkdownItalicInline>(Assert.Single(both.Children));
        Assert.Equal("both", Assert.IsType<MarkdownTextInline>(Assert.Single(innerItalic.Children)).Text);

        var strike = Assert.IsType<MarkdownStrikethroughInline>(para.Inlines[6]);
        Assert.Contains(strike.Children, x => x is MarkdownCodeInline);

        var doubleTick = Assert.IsType<MarkdownCodeInline>(para.Inlines[8]);
        Assert.Equal("code with ` tick", doubleTick.Code);

        string trailingText = Assert.IsType<MarkdownTextInline>(para.Inlines[^1]).Text;
        Assert.Contains("2 * 3 * 4", trailingText);
        Assert.Contains("snake_case_name", trailingText);
        Assert.Contains("*escaped*", trailingText);
    }

    [Fact]
    public void Parse_Links_ValidateHttpSchemeAndTrimBareUrlPunctuation()
    {
        string md = "[Safe](https://en.wikipedia.org/wiki/Foo_(bar)) "
            + "[BadJS](javascript:alert(1)) "
            + "[BadFile](file:///C:/Windows/win.ini) "
            + "官网https://github.com/LumiOwO/LumiTracker。 "
            + "(https://example.com/a(b))";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);
        var para = Assert.IsType<MarkdownParagraphBlock>(Assert.Single(doc.Blocks));

        var links = para.Inlines.OfType<MarkdownLinkInline>().ToList();
        Assert.Equal(3, links.Count);
        Assert.Equal("https://en.wikipedia.org/wiki/Foo_(bar)", links[0].Url);
        Assert.Equal("https://github.com/LumiOwO/LumiTracker", links[1].Url);
        Assert.Equal("https://example.com/a(b)", links[2].Url);

        string fullText = string.Concat(para.Inlines.OfType<MarkdownTextInline>().Select(t => t.Text));
        Assert.Contains("BadJS", fullText);
        Assert.Contains("BadFile", fullText);
        Assert.DoesNotContain("javascript:", fullText);
        Assert.DoesNotContain("file:///", fullText);
    }

    [Fact]
    public void Parse_LumiTrackerRarityBadges_AndV140Changelog()
    {
        string md = "### 新增功能\n"
            + "- ${\\color{#ed8e06}{\\textbf{[传说]}}}$ 支持记录我方「弃牌」与「调和」卡牌\n"
            + "- ${\\color{#db3fff}{\\textbf{[史诗]}}}$ 支持记录对手「洗入牌库」的卡牌\n"
            + "- ${\\color{#2a75e4}{\\textbf{[稀有]}}}$ 添加了 7.3 版本的新卡牌\n"
            + "- **[普通]** 普通条目\n"
            + "- ${\\color{#16a34a}{非粗体绿色}}$ 与 ${\\color{#zzzzzz}{坏颜色}}$";

        MarkdownDocument doc = MarkdownAstParser.Parse(md);
        Assert.Equal(2, doc.Blocks.Count);

        var list = Assert.IsType<MarkdownListBlock>(doc.Blocks[1]);
        Assert.Equal(5, list.Items.Count);

        var p0 = Assert.IsType<MarkdownParagraphBlock>(list.Items[0].Blocks[0]);
        var badge0 = Assert.IsType<MarkdownColorInline>(p0.Inlines[0]);
        Assert.Equal("#ed8e06", badge0.HexColor);
        Assert.True(badge0.IsBold);
        Assert.Equal("[传说]", Assert.IsType<MarkdownTextInline>(Assert.Single(badge0.Children)).Text);

        var p4 = Assert.IsType<MarkdownParagraphBlock>(list.Items[4].Blocks[0]);
        var nonBoldColor = Assert.IsType<MarkdownColorInline>(p4.Inlines[0]);
        Assert.Equal("#16a34a", nonBoldColor.HexColor);
        Assert.False(nonBoldColor.IsBold);
        Assert.Contains("#zzzzzz", Assert.IsType<MarkdownTextInline>(p4.Inlines[^1]).Text);
    }

    [Fact]
    public void Parse_DeeplyNestedAdversarialInput_DoesNotOverflow()
    {
        string deepQuote = string.Concat(Enumerable.Repeat("> ", 64)) + "leaf";
        string deepStars = string.Concat(Enumerable.Repeat("**a", 40)) + "x" + string.Concat(Enumerable.Repeat("a**", 40));

        MarkdownDocument doc1 = MarkdownAstParser.Parse(deepQuote);
        MarkdownDocument doc2 = MarkdownAstParser.Parse(deepStars);

        Assert.NotEmpty(doc1.Blocks);
        Assert.NotEmpty(doc2.Blocks);
    }
}
