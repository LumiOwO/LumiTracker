using LumiTracker.Controls;
using LumiTracker.Models;
using System.Globalization;
using System.Windows.Controls;
using System.Windows.Data;

namespace LumiTracker.Helpers
{
    public class SizeWithRatioConverter : IValueConverter
    {
        public object Convert(object value, Type targetType, object parameter, CultureInfo culture)
        {
            if (value is double size && parameter is string ratioStr)
            {
                // XAML constants always use a decimal point, regardless of UI culture.
                if (!double.TryParse(ratioStr, NumberStyles.Float, CultureInfo.InvariantCulture, out double ratio)
                    || !double.IsFinite(ratio) || ratio < 0)
                {
                    return DependencyProperty.UnsetValue;
                }

                double result = size * ratio;
                return double.IsFinite(result) ? Math.Max(result, 1.0) : DependencyProperty.UnsetValue;
            }
            return 1.0;
        }

        public object ConvertBack(object value, Type targetType, object parameter, CultureInfo culture)
        {
            throw new NotImplementedException();
        }
    }

    public class SizeWithRatioVariableConverter : IMultiValueConverter
    {
        public object Convert(object[] values, Type targetType, object parameter, CultureInfo culture)
        {
            if (values == null || values.Length != 2 || !(values[0] is double size) || !(values[1] is double ratio))
            {
                return 1.0;
            }

            return Math.Max(size * ratio, 1.0);
        }

        public object[] ConvertBack(object value, Type[] targetTypes, object parameter, CultureInfo culture)
        {
            throw new NotImplementedException();
        }
    }

    public class BooleanToGridLengthConverter : IValueConverter
    {
        public object Convert(object value, Type targetType, object parameter, CultureInfo culture)
        {
            if (!(value is bool isAuto))
            {
                return GridLength.Auto;
            }

            return isAuto ? GridLength.Auto : new GridLength(1, GridUnitType.Star);
        }

        public object ConvertBack(object value, Type targetType, object parameter, CultureInfo culture)
        {
            throw new NotImplementedException();
        }
    }

    public class ExpandableCardListMaxHeightConverter : IMultiValueConverter
    {
        public object Convert(object[] values, Type targetType, object parameter, CultureInfo culture)
        {
            if (values == null || values.Length != 6)
            {
                return 0.0;
            }
            if (!(values[0] is ItemsControl itemsControl))
            {
                return 0.0;
            }
            if (!(values[1] is int index))
            {
                return 0.0;
            }
            if (!(values[2] is double headerHeight))
            {
                return 0.0;
            }
            if (!(values[3] is double cardItemHeight))
            {
                return 0.0;
            }
            if (!(values[4] is int)) // NumberToTouch
            {
                return 0.0;
            }
            if (!(values[5] is double)) // ItemsControl.ActualHeight
            {
                return 0.0;
            }

            var dataItems = itemsControl.ItemsSource as IEnumerable<CardList>;
            if (dataItems == null)
            {
                return 0.0;
            }

            var lists = dataItems.ToArray();
            double remainHeight = Math.Max(itemsControl.ActualHeight - lists.Length * headerHeight, 0.0);
            var heights = LumiTracker.Core.Layout.ExpandableListLayout.AllocateMaxHeights(
                remainHeight, cardItemHeight, lists.Select(list => list.IsExpanded).ToArray(),
                lists.Select(list => list.View.Count).ToArray());
            return index >= 0 && index < heights.Length ? heights[index] : 0.0;
        }

        public object[] ConvertBack(object value, Type[] targetTypes, object parameter, CultureInfo culture)
        {
            throw new NotImplementedException();
        }
    }
}
