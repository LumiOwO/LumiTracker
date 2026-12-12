using LumiTracker.OB.ViewModels.Pages;
using Wpf.Ui.Controls;


namespace LumiTracker.OB.Views.Pages
{
    public partial class DuelPage : INavigableView<DuelViewModel>
    {
        public DuelViewModel ViewModel { get; }

        public DuelPage(DuelViewModel viewModel)
        {
            ViewModel = viewModel;
            DataContext = this;

            InitializeComponent();
        }
    }
}
