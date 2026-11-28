using Newtonsoft.Json.Linq;
using Microsoft.Extensions.Logging;
using System.Diagnostics;

namespace LumiTracker.Config
{
    public struct Vec4f
    {
        public float x { get; set; } = 0;
        public float y { get; set; } = 0;
        public float z { get; set; } = 0;
        public float w { get; set; } = 0;

        public float r { get => x; set => x = value; }
        public float g { get => y; set => y = value; }
        public float b { get => z; set => z = value; }
        public float a { get => w; set => w = value; }

        public Vec4f()
        {
            x = 0;
            y = 0;
            z = 0;
            w = 0;
        }

        public Vec4f(float x, float y, float z, float w)
        {
            this.x = x;
            this.y = y;
            this.z = z;
            this.w = w;
        }

        public Vec4f(float[]? values)
        {
            values ??= [];
            x = values.Length > 0 ? values[0] : 0;
            y = values.Length > 1 ? values[1] : 0;
            z = values.Length > 2 ? values[2] : 0;
            w = values.Length > 3 ? values[3] : 0;
        }

        public float this[int index]
        {
            get
            {
                return index switch
                {
                    0 => x,
                    1 => y,
                    2 => z,
                    3 => w,
                    _ => throw new IndexOutOfRangeException($"Index {index} out of range [0-3]"),
                };
            }
            set
            {
                switch (index)
                {
                    case 0: x = value; break;
                    case 1: y = value; break;
                    case 2: z = value; break;
                    case 3: w = value; break;
                    default: throw new IndexOutOfRangeException($"Index {index} out of range [0-3]");
                }
            }
        }
    }

    public static class RegionUtils
    {
        public static bool Loaded
        {
            get => Configuration.Current.Regions.Loaded;
            set => Configuration.Current.Regions.Loaded = value;
        }

        public static ERatioType GetRatioType(int clientWidth, int clientHeight) => Configuration.Current.Regions.GetRatioType(clientWidth, clientHeight);
        public static Vec4f Get(ERatioType ratioType, ERegionType regionType) => Configuration.Current.Regions.Get(ratioType, regionType);
    }
}
