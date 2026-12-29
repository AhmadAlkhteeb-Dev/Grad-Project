using Microsoft.AspNetCore.Mvc;
using SmartHR_Platform.Models;
using System.Diagnostics;

namespace SmartHR_Platform.Controllers
{
    public class HomeController : Controller
    {
        private readonly ILogger<HomeController> _logger;

        public HomeController(ILogger<HomeController> logger)
        {
            _logger = logger;
        }

        public IActionResult Index()
            => RedirectToAction(nameof(DashboardController.PublicHome), "Dashboard");

        public IActionResult Privacy()
            => RedirectToAction(nameof(DashboardController.PublicHome), "Dashboard");

        [ResponseCache(Duration = 0, Location = ResponseCacheLocation.None, NoStore = true)]
        public IActionResult Error()
        {
            return View(new ErrorViewModel { RequestId = Activity.Current?.Id ?? HttpContext.TraceIdentifier });
        }
    }
}