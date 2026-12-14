using System.Diagnostics;
using System.Windows;
using System.Windows.Documents;
using System.Windows.Input;
using System.Windows.Media;
using System.Windows.Navigation;
using LumiTracker.Config;
using LumiTracker.Core.Markdown;
using Microsoft.Extensions.Logging;

public static class MarkdownParser
{
    private const double TextFontSize = 15.5;
    private const double InlineCodeFontSize = 14.0;
    private const double CodeBlockFontSize = 13.5;
    private const double TableFontSize = 14.0;

    private static readonly FontFamily CodeFontFamily = new("Cascadia Mono, Consolas, Courier New");

    private static readonly Brush FallbackLinkBrush = CreateFrozenBrush(Color.FromRgb(0x3B, 0x82, 0xF6));
    private static readonly Brush FallbackAccentBrush = CreateFrozenBrush(Color.FromRgb(0x3B, 0x82, 0xF6));
    private static readonly Brush FallbackCodeBgBrush = CreateFrozenBrush(Color.FromArgb(0x24, 0x80, 0x80, 0x80));
    private static readonly Brush FallbackSubtleBgBrush = CreateFrozenBrush(Color.FromArgb(0x14, 0x80, 0x80, 0x80));
    private static readonly Brush FallbackBorderBrush = CreateFrozenBrush(Color.FromArgb(0x45, 0x80, 0x80, 0x80));
    private static readonly Brush FallbackMutedTextBrush = CreateFrozenBrush(Color.FromArgb(0xB0, 0x80, 0x80, 0x80));

    public static void ParseMarkdown(FlowDocument document, string markdown)
    {
        ELanguage lang = Configuration.GetELanguage();
        TextAlignment defaultAlignment = lang == ELanguage.en_US ? TextAlignment.Justify : TextAlignment.Left;

        document.Blocks.Clear();
        document.PagePadding = new Thickness(0);
        document.TextAlignment = defaultAlignment;
        document.FontSize = TextFontSize;

        MarkdownDocument parsed = MarkdownAstParser.Parse(markdown);
        bool isFirst = true;
        foreach (MarkdownBlock block in parsed.Blocks)
        {
            document.Blocks.Add(RenderBlock(block, isFirst, listDepth: 0, defaultAlignment));
            isFirst = false;
        }

        // Keep comfortable bottom breathing room inside the scrollable dialog.
        document.Blocks.Add(new Paragraph
        {
            Margin = new Thickness(0, 6, 0, 0),
            Padding = new Thickness(0),
            FontSize = 4,
            LineHeight = 4,
        });
    }

    private static Block RenderBlock(MarkdownBlock block, bool isFirst, int listDepth, TextAlignment defaultAlignment)
    {
        return block switch
        {
            MarkdownHeadingBlock heading => RenderHeading(heading, isFirst),
            MarkdownParagraphBlock paragraph => RenderParagraph(paragraph, isFirst, defaultAlignment),
            MarkdownListBlock list => RenderList(list, isFirst, listDepth, defaultAlignment),
            MarkdownBlockquoteBlock quote => RenderBlockquote(quote, isFirst, defaultAlignment),
            MarkdownCodeBlock code => RenderCodeBlock(code, isFirst),
            MarkdownHorizontalRuleBlock => RenderHorizontalRule(isFirst),
            MarkdownTableBlock table => RenderTable(table, isFirst),
            _ => new Paragraph(),
        };
    }

    private static Paragraph RenderHeading(MarkdownHeadingBlock heading, bool isFirst)
    {
        (double fontSize, double topMargin, double bottomMargin) = heading.Level switch
        {
            1 => (21.0, 16.0, 6.0),
            2 => (19.0, 14.0, 5.0),
            3 => (17.5, 12.0, 4.0),
            _ => (16.0, 10.0, 3.0),
        };

        var paragraph = new Paragraph
        {
            FontSize = fontSize,
            FontWeight = FontWeights.Bold,
            TextAlignment = TextAlignment.Left,
            Margin = new Thickness(0, isFirst ? 0 : topMargin, 0, bottomMargin),
            Padding = new Thickness(0),
        };
        AppendInlines(paragraph.Inlines, heading.Inlines, fontSize);
        return paragraph;
    }

    private static Paragraph RenderParagraph(MarkdownParagraphBlock block, bool isFirst, TextAlignment alignment)
    {
        var paragraph = new Paragraph
        {
            TextAlignment = alignment,
            Margin = new Thickness(0, isFirst ? 0 : 4, 0, 6),
            Padding = new Thickness(0),
        };
        AppendInlines(paragraph.Inlines, block.Inlines, TextFontSize);
        return paragraph;
    }

    private static List RenderList(MarkdownListBlock listBlock, bool isFirst, int listDepth, TextAlignment defaultAlignment)
    {
        TextMarkerStyle marker = listBlock.Ordered
            ? TextMarkerStyle.Decimal
            : TextMarkerStyle.Disc;

        double topMargin = listDepth == 0 ? (isFirst ? 0 : 3) : 2;
        double bottomMargin = listDepth == 0 ? 6 : 2;

        var list = new List
        {
            MarkerStyle = marker,
            StartIndex = Math.Max(1, listBlock.StartNumber),
            MarkerOffset = 6,
            Padding = new Thickness(listDepth == 0 ? 20 : 18, 0, 0, 0),
            Margin = new Thickness(0, topMargin, 0, bottomMargin),
        };

        foreach (MarkdownListItem item in listBlock.Items)
        {
            var listItem = new ListItem
            {
                Margin = new Thickness(0, 1, 0, 2),
                Padding = new Thickness(0),
            };

            bool itemFirst = true;
            foreach (MarkdownBlock child in item.Blocks)
            {
                Block rendered = child is MarkdownParagraphBlock itemPara
                    ? RenderListItemParagraph(itemPara, defaultAlignment)
                    : RenderBlock(child, itemFirst, listDepth + 1, defaultAlignment);
                listItem.Blocks.Add(rendered);
                itemFirst = false;
            }

            list.ListItems.Add(listItem);
        }

        return list;
    }

    private static Paragraph RenderListItemParagraph(MarkdownParagraphBlock block, TextAlignment alignment)
    {
        var paragraph = new Paragraph
        {
            TextAlignment = alignment,
            Margin = new Thickness(0, 1, 0, 1),
            Padding = new Thickness(0),
        };
        AppendInlines(paragraph.Inlines, block.Inlines, TextFontSize);
        return paragraph;
    }

    private static Section RenderBlockquote(MarkdownBlockquoteBlock quote, bool isFirst, TextAlignment defaultAlignment)
    {
        var section = new Section
        {
            BorderThickness = new Thickness(3, 0, 0, 0),
            BorderBrush = ResolveBrush("AccentFillColorDefaultBrush", FallbackAccentBrush),
            Background = ResolveBrush("SubtleFillColorSecondaryBrush", FallbackSubtleBgBrush),
            Foreground = ResolveBrush("TextFillColorSecondaryBrush", FallbackMutedTextBrush),
            Padding = new Thickness(12, 6, 10, 6),
            Margin = new Thickness(0, isFirst ? 2 : 6, 0, 8),
        };

        bool innerFirst = true;
        foreach (MarkdownBlock child in quote.Blocks)
        {
            Block rendered = RenderBlock(child, innerFirst, listDepth: 0, defaultAlignment);
            if (innerFirst && rendered is Paragraph p)
            {
                p.Margin = new Thickness(0, 0, 0, 4);
            }
            section.Blocks.Add(rendered);
            innerFirst = false;
        }

        if (section.Blocks.LastBlock is Paragraph lastPara)
        {
            lastPara.Margin = new Thickness(lastPara.Margin.Left, lastPara.Margin.Top, lastPara.Margin.Right, 0);
        }

        return section;
    }

    private static Section RenderCodeBlock(MarkdownCodeBlock code, bool isFirst)
    {
        var section = new Section
        {
            Background = ResolveBrush("ControlFillColorSecondaryBrush", FallbackCodeBgBrush),
            BorderBrush = ResolveBrush("ControlElevationBorderBrush", FallbackBorderBrush),
            BorderThickness = new Thickness(1),
            Padding = new Thickness(10, 8, 10, 8),
            Margin = new Thickness(0, isFirst ? 2 : 6, 0, 8),
        };

        if (!string.IsNullOrWhiteSpace(code.Language))
        {
            section.Blocks.Add(new Paragraph(new Run(code.Language))
            {
                FontFamily = CodeFontFamily,
                FontSize = 11.5,
                Foreground = ResolveBrush("TextFillColorSecondaryBrush", FallbackMutedTextBrush),
                TextAlignment = TextAlignment.Left,
                Margin = new Thickness(0, 0, 0, 4),
                Padding = new Thickness(0),
            });
        }

        var codePara = new Paragraph
        {
            FontFamily = CodeFontFamily,
            FontSize = CodeBlockFontSize,
            TextAlignment = TextAlignment.Left,
            Margin = new Thickness(0),
            Padding = new Thickness(0),
        };

        string[] codeLines = code.Code.Split('\n');
        for (int i = 0; i < codeLines.Length; i++)
        {
            if (i > 0)
            {
                codePara.Inlines.Add(new LineBreak());
            }
            codePara.Inlines.Add(new Run(codeLines[i]));
        }

        section.Blocks.Add(codePara);
        return section;
    }

    private static Paragraph RenderHorizontalRule(bool isFirst)
    {
        return new Paragraph
        {
            BorderThickness = new Thickness(0, 0, 0, 1),
            BorderBrush = ResolveBrush("DividerStrokeColorDefaultBrush", FallbackBorderBrush),
            FontSize = 2,
            LineHeight = 2,
            Margin = new Thickness(0, isFirst ? 4 : 8, 0, 10),
            Padding = new Thickness(0),
        };
    }

    private static Table RenderTable(MarkdownTableBlock tableBlock, bool isFirst)
    {
        Brush borderBrush = ResolveBrush("ControlElevationBorderBrush", FallbackBorderBrush);
        Brush headerBg = ResolveBrush("ControlFillColorSecondaryBrush", FallbackCodeBgBrush);
        Brush stripeBg = ResolveBrush("SubtleFillColorSecondaryBrush", FallbackSubtleBgBrush);

        var table = new Table
        {
            CellSpacing = 0,
            FontSize = TableFontSize,
            TextAlignment = TextAlignment.Left,
            BorderBrush = borderBrush,
            BorderThickness = new Thickness(1, 1, 0, 0),
            Margin = new Thickness(0, isFirst ? 2 : 6, 0, 10),
        };

        for (int c = 0; c < tableBlock.Headers.Count; c++)
        {
            table.Columns.Add(new TableColumn { Width = GridLength.Auto });
        }

        var headerGroup = new TableRowGroup();
        var headerRow = new TableRow
        {
            Background = headerBg,
            FontWeight = FontWeights.SemiBold,
        };
        for (int c = 0; c < tableBlock.Headers.Count; c++)
        {
            TextAlignment align = ToTextAlignment(c < tableBlock.Alignments.Count ? tableBlock.Alignments[c] : EMarkdownTableAlignment.Left);
            headerRow.Cells.Add(CreateTableCell(tableBlock.Headers[c], align, borderBrush));
        }
        headerGroup.Rows.Add(headerRow);
        table.RowGroups.Add(headerGroup);

        var bodyGroup = new TableRowGroup();
        for (int r = 0; r < tableBlock.Rows.Count; r++)
        {
            var bodyRow = new TableRow();
            if (r % 2 == 1)
            {
                bodyRow.Background = stripeBg;
            }

            IReadOnlyList<IReadOnlyList<MarkdownInline>> rowCells = tableBlock.Rows[r];
            for (int c = 0; c < tableBlock.Headers.Count; c++)
            {
                TextAlignment align = ToTextAlignment(c < tableBlock.Alignments.Count ? tableBlock.Alignments[c] : EMarkdownTableAlignment.Left);
                IReadOnlyList<MarkdownInline> cellInlines = c < rowCells.Count ? rowCells[c] : [];
                bodyRow.Cells.Add(CreateTableCell(cellInlines, align, borderBrush));
            }
            bodyGroup.Rows.Add(bodyRow);
        }
        table.RowGroups.Add(bodyGroup);

        return table;
    }

    private static TableCell CreateTableCell(IReadOnlyList<MarkdownInline> inlines, TextAlignment alignment, Brush borderBrush)
    {
        var para = new Paragraph
        {
            TextAlignment = alignment,
            Margin = new Thickness(0),
            Padding = new Thickness(0),
        };
        AppendInlines(para.Inlines, inlines, TableFontSize);

        return new TableCell(para)
        {
            BorderBrush = borderBrush,
            BorderThickness = new Thickness(0, 0, 1, 1),
            Padding = new Thickness(8, 5, 8, 5),
        };
    }

    private static TextAlignment ToTextAlignment(EMarkdownTableAlignment alignment)
    {
        return alignment switch
        {
            EMarkdownTableAlignment.Center => TextAlignment.Center,
            EMarkdownTableAlignment.Right => TextAlignment.Right,
            _ => TextAlignment.Left,
        };
    }

    private static void AppendInlines(InlineCollection target, IReadOnlyList<MarkdownInline> inlines, double baseFontSize)
    {
        foreach (MarkdownInline node in inlines)
        {
            target.Add(RenderInline(node, baseFontSize));
        }
    }

    private static Inline RenderInline(MarkdownInline node, double baseFontSize)
    {
        switch (node)
        {
            case MarkdownTextInline text:
                return new Run(text.Text);

            case MarkdownLineBreakInline:
                return new LineBreak();

            case MarkdownBoldInline bold:
            {
                var span = new Span { FontWeight = FontWeights.Bold };
                AppendInlines(span.Inlines, bold.Children, baseFontSize);
                return span;
            }

            case MarkdownItalicInline italic:
            {
                var span = new Span { FontStyle = FontStyles.Italic };
                AppendInlines(span.Inlines, italic.Children, baseFontSize);
                return span;
            }

            case MarkdownStrikethroughInline strike:
            {
                var span = new Span { TextDecorations = TextDecorations.Strikethrough };
                AppendInlines(span.Inlines, strike.Children, baseFontSize);
                return span;
            }

            case MarkdownCodeInline code:
                return new Run(code.Code)
                {
                    FontFamily = CodeFontFamily,
                    FontSize = Math.Min(InlineCodeFontSize, baseFontSize),
                    Background = ResolveBrush("ControlFillColorSecondaryBrush", FallbackCodeBgBrush),
                };

            case MarkdownColorInline colored:
            {
                var span = new Span
                {
                    Foreground = ParseHexBrush(colored.HexColor),
                };
                if (colored.IsBold)
                {
                    span.FontWeight = FontWeights.Bold;
                }
                AppendInlines(span.Inlines, colored.Children, baseFontSize);
                return span;
            }

            case MarkdownLinkInline link:
                return RenderHyperlink(link, baseFontSize);

            default:
                return new Run(string.Empty);
        }
    }

    private static Inline RenderHyperlink(MarkdownLinkInline link, double baseFontSize)
    {
        if (!MarkdownAstParser.TryValidateSafeHttpUrl(link.Url, out string safeUrl))
        {
            var fallbackSpan = new Span();
            AppendInlines(fallbackSpan.Inlines, link.Label, baseFontSize);
            return fallbackSpan;
        }

        var hyperlink = new Hyperlink
        {
            NavigateUri = new Uri(safeUrl, UriKind.Absolute),
            Foreground = ResolveBrush("AccentTextFillColorPrimaryBrush", FallbackLinkBrush),
            Cursor = Cursors.Hand,
            ToolTip = safeUrl,
        };
        hyperlink.RequestNavigate += OnHyperlinkRequestNavigate;
        AppendInlines(hyperlink.Inlines, link.Label, baseFontSize);
        return hyperlink;
    }

    private static void OnHyperlinkRequestNavigate(object sender, RequestNavigateEventArgs e)
    {
        e.Handled = true;
        if (e.Uri == null || !MarkdownAstParser.TryValidateSafeHttpUrl(e.Uri.AbsoluteUri, out string safeUrl))
        {
            return;
        }

        try
        {
            Process.Start(new ProcessStartInfo(safeUrl) { UseShellExecute = true });
        }
        catch (Exception ex)
        {
            Configuration.Logger.LogError($"Failed to open link '{safeUrl}': {ex.Message}");
        }
    }

    private static Brush ParseHexBrush(string hexColor)
    {
        try
        {
            object? converted = ColorConverter.ConvertFromString(hexColor);
            if (converted is Color color)
            {
                return CreateFrozenBrush(color);
            }
        }
        catch (FormatException)
        {
            // Fall through to theme foreground if a color literal is malformed.
        }

        return ResolveBrush("TextFillColorPrimaryBrush", Brushes.White);
    }

    private static Brush ResolveBrush(string resourceKey, Brush fallback)
    {
        if (Application.Current?.TryFindResource(resourceKey) is Brush brush)
        {
            return brush;
        }
        return fallback;
    }

    private static SolidColorBrush CreateFrozenBrush(Color color)
    {
        var brush = new SolidColorBrush(color);
        brush.Freeze();
        return brush;
    }
}
