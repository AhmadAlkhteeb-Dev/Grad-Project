#nullable enable
using System;
using System.Linq;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using SmartHR.Data;
using SmartHR_Platform.Models;

namespace SmartHR.Controllers
{
    public interface IMultiRoleService
    {
        EmployeeDashboardViewModel? BuildEmployeeDashboard(string employeeCode);
        ManagerDashboardViewModel? BuildManagerDashboard(string employeeCode);
        HrDashboardViewModel BuildHrDashboard();
        PublicVisitorViewModel BuildPublicVisitorView();
    }

    public class MultiRoleService : IMultiRoleService
    {
        private readonly AppDbContext _db;

        public MultiRoleService(AppDbContext db)
        {
            _db = db;
        }

        private static string RequestState(string manager, string hr)
        {
            if (manager == "Rejected" || hr == "Rejected") return "مرفوض";
            if (manager == "Approved" && hr == "Approved") return "مقبول";
            return "قيد المراجعة";
        }

        public EmployeeDashboardViewModel? BuildEmployeeDashboard(string employeeCode)
        {
            var employee = _db.Employees.AsNoTracking()
                .Include(e => e.Department)
                .SingleOrDefault(e => e.EmployeeCode == employeeCode && e.Status == "Active");
            if (employee == null) return null;

            var requests = _db.EmployeeRequests.AsNoTracking()
                .Where(r => r.EmployeeId == employee.EmployeeId && r.RequestType != "AnonymousReport")
                .OrderByDescending(r => r.CreatedAt)
                .Select(r => new { r.RequestId, r.Title, r.Description, r.ManagerStatus, r.HRStatus })
                .ToList();

            return new EmployeeDashboardViewModel
            {
                EmployeeName = employee.FullName,
                Department = employee.Department?.DepartmentName ?? "غير محدد",
                Salary = Convert.ToDecimal(employee.CurrentSalary),
                MyRequests = requests.Select(r =>
                    $"#{r.RequestId} - {r.Title} ({RequestState(r.ManagerStatus, r.HRStatus)}): {r.Description}")
                    .ToList()
            };
        }

        public ManagerDashboardViewModel? BuildManagerDashboard(string employeeCode)
        {
            var manager = _db.Employees.AsNoTracking()
                .SingleOrDefault(e => e.EmployeeCode == employeeCode && e.Status == "Active");
            if (manager == null) return null;

            var team = _db.Employees.AsNoTracking()
                .Where(e => e.ManagerId == manager.EmployeeId && e.Status == "Active");

            var pending = (from r in _db.EmployeeRequests.AsNoTracking()
                           from e in team
                           where r.EmployeeId == e.EmployeeId
                              && r.RequestType != "AnonymousReport"
                              && r.ManagerStatus == "Pending" && r.HRStatus != "Rejected"
                           orderby r.CreatedAt descending
                           select new
                           {
                               r.RequestId,
                               e.FullName,
                               r.Title,
                               Department = e.Department == null ? "غير محدد" : e.Department.DepartmentName
                           })
                           .ToList();

            return new ManagerDashboardViewModel
            {
                ManagerName = manager.FullName,
                TeamSize = team.Count(),
                PendingTeamRequests = pending.Select(r =>
                    $"#{r.RequestId} - {r.FullName} ({r.Department}): {r.Title}").ToList()
            };
        }

        public HrDashboardViewModel BuildHrDashboard()
        {
            var predictions = _db.AttritionPredictions.AsNoTracking()
                .Where(p => p.IsLatest)
                .Select(p => new { p.RiskLevel, p.RiskProbability }).ToList();

            return new HrDashboardViewModel
            {
                TotalEmployees = _db.Employees.Count(e => e.Status == "Active"),
                CriticalAtRisk = predictions.Count(p =>
                    string.Equals(p.RiskLevel, "high", StringComparison.OrdinalIgnoreCase)),
                // Existing demo estimates from the original view model mapping.
                TotalTurnoverCost = 3000000m,
                CompanyStabilityIndex = predictions.Count == 0 ? 88.0 :
                    Math.Round(100.0 - predictions.Average(p => (double)p.RiskProbability), 1)
            };
        }

        public PublicVisitorViewModel BuildPublicVisitorView()
        {
            return new PublicVisitorViewModel
            {
                PlatformTitle = "منصة الذكاء الاصطناعي لاستقرار الكفاءات",
                PublicMessage = "نظام متطور للتنبؤ بالدوران الوظيفي وتحليل ارتباط الموظفين",
                IsRegistered = false
            };
        }
    }

    [ResponseCache(NoStore = true, Location = ResponseCacheLocation.None)]
    public class MultiRoleController : Controller
    {
        private readonly IMultiRoleService _service;
        private readonly AppDbContext _db;

        public MultiRoleController(IMultiRoleService service, AppDbContext db)
        {
            _service = service;
            _db = db;
        }

        private IActionResult LoginAgain()
        {
            HttpContext.Session.Clear();
            return RedirectToAction("Login", "Dashboard");
        }

        private IActionResult? CheckAccess(string requiredRole, out string code)
        {
            var session = HttpContext.Session;
            code = session.GetString("SmartHR_Identifier") ?? string.Empty;
            var role = session.GetString("SmartHR_Role");
            if (string.IsNullOrWhiteSpace(code) || string.IsNullOrWhiteSpace(role) ||
                string.IsNullOrWhiteSpace(session.GetString("SmartHR_UserName")))
                return LoginAgain();

            var employeeCode = code;
            var storedRole = _db.Employees.AsNoTracking()
                .Where(e => e.EmployeeCode == employeeCode && e.Status == "Active")
                .Select(e => e.Role).SingleOrDefault();

            var currentRole = (storedRole ?? "").Trim().ToLowerInvariant() switch
            {
                "admin" or "administrator" or "مدير النظام" => "Admin",
                "hr" or "human resources" or "موارد بشرية" => "HR",
                "manager" or "مدير" or "مدير مباشر" => "Manager",
                "employee" or "موظف" => "Employee",
                _ => null
            };

            if (currentRole == null || !string.Equals(role, currentRole, StringComparison.OrdinalIgnoreCase))
                return LoginAgain();

            if (currentRole != requiredRole && currentRole != "Admin")
                return StatusCode(403, "ليس لديك صلاحية للوصول إلى هذه الصفحة.");

            return null;
        }

        [HttpGet]
        public IActionResult Employee()
        {
            var denied = CheckAccess("Employee", out var code);
            if (denied != null) return denied;
            var model = _service.BuildEmployeeDashboard(code);
            if (model == null) return LoginAgain();
            return View(model);
        }

        [HttpGet]
        public IActionResult Manager()
        {
            var denied = CheckAccess("Manager", out var code);
            if (denied != null) return denied;
            var model = _service.BuildManagerDashboard(code);
            if (model == null) return LoginAgain();
            return View(model);
        }

        [HttpGet]
        public IActionResult HR()
        {
            var denied = CheckAccess("HR", out _);
            if (denied != null) return denied;
            return View(_service.BuildHrDashboard());
        }

        [HttpGet]
        public IActionResult PublicVisitor() => View(_service.BuildPublicVisitorView());
    }
}