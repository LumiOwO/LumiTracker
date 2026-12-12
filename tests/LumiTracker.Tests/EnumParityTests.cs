using System.Globalization;
using System.Text.RegularExpressions;
using Xunit;

namespace LumiTracker.Tests
{
    public class EnumParityTests
    {
        private static readonly string[] Shared =
        [
            "ELanguage",
            "EClientType",
            "ECaptureType",
            "EInputType",
            "EGameEvent",
            "ERegionType",
            "ERatioType",
            "EActionCardType",
            "EElementType",
            "ECostType",
            "EActionCard",
            "ECharacterCard",
        ];

        [Fact]
        public void SharedEnumsMatchEveryMemberValueAndAlias()
        {
            string root = TestWorkspace.RepoRoot;
            var csharp = ParseCSharp(File.ReadAllText(Path.Combine(root, "src/LumiTracker.Config/Enums.cs"))
                + File.ReadAllText(Path.Combine(root, "src/LumiTracker.Config/Enums.gen.cs")));
            var python = ParsePython(File.ReadAllText(Path.Combine(root, "src/LumiTracker.Watcher/watcher/enums.py"))
                + "\n" + File.ReadAllText(Path.Combine(root, "src/LumiTracker.Watcher/watcher/_enums_gen.py")));
            Assert.Equal(Shared.Append("EClosingBehavior").Order(), csharp.Keys.Order());
            Assert.Equal(Shared.Concat(["EGamePhase", "ETurn"]).Order(), python.Keys.Order());
            foreach (string name in Shared)
            {
                Assert.Equal(csharp[name].OrderBy(pair => pair.Key), python[name].OrderBy(pair => pair.Key));
            }
        }

        private static Dictionary<string, Dictionary<string, int>> ParseCSharp(string source)
        {
            source = Regex.Replace(source, @"//[^\r\n]*|/\*.*?\*/", "", RegexOptions.Singleline);
            var result = new Dictionary<string, Dictionary<string, int>>();
            foreach (Match definition in Regex.Matches(source, @"public\s+enum\s+(\w+)(?:\s*:\s*\w+)?\s*\{([^}]+)\}"))
            {
                var members = new Dictionary<string, int>();
                result.Add(definition.Groups[1].Value, members);
                int previous = -1;
                foreach (string raw in definition.Groups[2].Value.Split(',', StringSplitOptions.RemoveEmptyEntries))
                {
                    string entry = raw.Trim();
                    if (entry.Length == 0) continue;
                    string[] parts = entry.Split('=', 2, StringSplitOptions.TrimEntries);
                    int value = parts.Length == 1 ? previous + 1 : Evaluate(parts[1], members, result);
                    members.Add(parts[0], value);
                    previous = value;
                }
            }
            return result;
        }

        private static Dictionary<string, Dictionary<string, int>> ParsePython(string source)
        {
            var result = new Dictionary<string, Dictionary<string, int>>();
            Dictionary<string, int>? members = null;
            foreach (string raw in source.Split('\n'))
            {
                string line = raw.Split('#', 2)[0].TrimEnd();
                var definition = Regex.Match(line, @"^class (\w+)\(enum\.Enum\):$");
                if (definition.Success)
                {
                    members = new Dictionary<string, int>();
                    result.Add(definition.Groups[1].Value, members);
                    continue;
                }
                if (line.Length > 0 && !char.IsWhiteSpace(line[0])) members = null;
                var assignment = Regex.Match(line, @"^    (\w+)\s*=\s*(.+)$");
                if (members == null || !assignment.Success) continue;
                string expression = assignment.Groups[2].Value;
                int value = expression == "enum.auto()"
                    ? (members.Count == 0 ? 1 : members.Values.Max() + 1) : Evaluate(expression, members, result);
                members.Add(assignment.Groups[1].Value, value);
            }
            return result;
        }

        private static int Evaluate(string expression, Dictionary<string, int> members,
            Dictionary<string, Dictionary<string, int>> enums)
        {
            expression = expression.Replace(".value", "");
            int total = 0;
            foreach (string part in Regex.Split(expression, @"(?=[+-])"))
            {
                string term = part.Trim();
                if (term.Length == 0) continue;
                int sign = term.StartsWith('-') ? -1 : 1;
                term = term.TrimStart('+', '-').Trim();
                int value;
                if (!int.TryParse(term, NumberStyles.Integer, CultureInfo.InvariantCulture, out value))
                {
                    string[] symbol = term.Split('.');
                    value = symbol.Length == 2 ? enums[symbol[0]][symbol[1]] : members[term];
                }
                total += sign * value;
            }
            return total;
        }
    }
}
