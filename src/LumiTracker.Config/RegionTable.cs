using Newtonsoft.Json.Linq;
using Microsoft.Extensions.Logging;
using System.Diagnostics;

namespace LumiTracker.Config
{
    public sealed class RegionTable
    {
        private readonly ILogger _logger;
        private readonly Vec4f[,] _regions;
        public bool Loaded { get; set; } = false;

        public RegionTable(string assetsDir, ILogger logger)
        {
            _logger = logger;
            _regions = new Vec4f[
                (int)ERatioType.NumRatioTypes,
                (int)ERegionType.NumRegionTypes
            ];

            var path = Path.Combine(assetsDir, "regions.json");
            JObject? json = null;
            try
            {
                if (File.Exists(path)) json = JObject.Parse(File.ReadAllText(path));
            }
            catch (Exception ex)
            {
                _logger.LogError($"[RegionTable] Failed to load regions.json: {ex.Message}");
            }
            if (json == null)
            {
                _logger.LogError("[RegionTable] Failed to load regions.json");
                return;
            }

            try
            {
                for (ERatioType ratio = 0; ratio < ERatioType.NumRatioTypes; ratio++)
                {
                    if (!json.TryGetValue(ratio.ToString(), out JToken? innerToken)) continue;
                    JObject? innerJson = innerToken as JObject;
                    if (innerJson == null) continue;

                    for (ERegionType region = 0; region < ERegionType.NumRegionTypes; region++)
                    {
                        if (!innerJson.TryGetValue(region.ToString(), out JToken? valuesToken)) continue;

                        float[] values = valuesToken.ToObject<float[]>() ?? [];
                        _regions[(int)ratio, (int)region] = new Vec4f(values);
                    }
                }

                Loaded = true;
            }
            catch (Exception ex)
            {
                _logger.LogError($"[RegionTable] Failed to parse regions.json: {ex.Message}");
            }
        }

        public ERatioType GetRatioType(int clientWidth, int clientHeight)
        {
            const double epsilon = 0.005;
            double ratio = (double)clientWidth / clientHeight;

            if (Math.Abs(ratio - 16.0 / 9) < epsilon)
                return ERatioType.E16_9;
            else if (Math.Abs(ratio - 16.0 / 10) < epsilon)
                return ERatioType.E16_10;
            else if (Math.Abs(ratio - 64.0 / 27) < epsilon)
                return ERatioType.E64_27;
            else if (Math.Abs(ratio - 43.0 / 18) < epsilon)
                return ERatioType.E43_18;
            else if (Math.Abs(ratio - 12.0 / 5) < epsilon)
                return ERatioType.E12_5;

            _logger.LogDebug($"[GetRatioType] Current client rect's ratio is unsupported: {clientWidth} / {clientHeight} = {ratio}");
            return ERatioType.E16_9; // Default
        }

        public Vec4f Get(ERatioType ratioType, ERegionType regionType)
        {
            Debug.Assert(ratioType < ERatioType.NumRatioTypes && regionType < ERegionType.NumRegionTypes);
            return _regions[(int)ratioType, (int)regionType];
        }
    }
}
