#nullable enable
using System;
using System.Linq;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using SmartHR.Data;
using RiskSet = SmartHR_Platform.Controllers.RiskSet;
using SmartHR_Platform.Models;

using System.Collections.Generic;
using System.ComponentModel.DataAnnotations;
using System.IO;
using System.Text.Json;
using Microsoft.AspNetCore.DataProtection;
using Microsoft.AspNetCore.Hosting;
using DbEmployee = SmartHR.Models.Employee;
using DbRequest = SmartHR.Models.EmployeeRequest;
using IDashboardService = SmartHR_Platform.Controllers.IDashboardService;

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
        private readonly IDashboardService _dashboard;

        public MultiRoleService(AppDbContext db, IDashboardService dashboard)
        {
            _db = db;
            _dashboard = dashboard;
        }

        private static string RequestState(string manager, string hr)
        {
            if (manager == "Rejected" || hr == "Rejected") return "مرفوض";
            if (manager == "Approved" && hr == "Approved") return "مقبول";
            return manager == "Approved" ? "بانتظار قرار الموارد البشرية" : "بانتظار مراجعة المدير";
        }

        public EmployeeDashboardViewModel? BuildEmployeeDashboard(string employeeCode)
        {
            var employee = _db.Employees.AsNoTracking()
                .Include(e => e.Department)
                .SingleOrDefault(e => e.EmployeeCode == employeeCode && e.Status == "Active");
            if (employee == null || MultiRoles.Key(employee.Role) is not ("Employee" or "Admin")) return null;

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
            if (manager == null || MultiRoles.Key(manager.Role) is not ("Manager" or "Admin")) return null;

            var team = _db.Employees.AsNoTracking()
                .Where(e => e.ManagerId == manager.EmployeeId && e.EmployeeId != manager.EmployeeId && e.Status == "Active");

            var pending = (from r in _db.EmployeeRequests.AsNoTracking()
                           from e in team
                           where r.EmployeeId == e.EmployeeId
                              && r.RequestType != "AnonymousReport"
                              && r.ManagerStatus == "Pending" && r.HRStatus == "Pending"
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
            var risk = CompanyRisk;
            var stability = _dashboard.CalculateHrStability(risk);
            return new HrDashboardViewModel
            {
                TotalEmployees = risk.Summary.Active,
                CriticalAtRisk = risk.Summary.High,
                TotalTurnoverCost = 3000000m,
                CompanyStabilityIndex = stability.HasEnoughData
                    ? stability.Score
                    : (risk.Rows.Count == 0 ? 0.0 : Math.Round(100.0 - risk.Rows.Average(RiskSet.Percent), 1))
            };
        }

        private RiskSet? _companyRisk;
        internal RiskSet CompanyRisk => _companyRisk ??= RiskSet.Load(_db, null);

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

    public static class MultiRoles
    {
        public static string Key(string? s) => s?.Trim().ToLowerInvariant() switch
        {
            "hr" or "human resources" or "موارد بشرية" => "HR",
            "employee" or "موظف" => "Employee",
            "manager" or "مدير" or "مدير مباشر" => "Manager",
            "admin" or "administrator" or "مدير النظام" => "Admin",
            _ => ""
        };
    }

    public sealed record HrRiskReason(string Name, double Percent, string Reason);

    public record WorkNote(int To, string From, string Kind, string Body, DateTimeOffset At);
    internal sealed class WorkNotes(IWebHostEnvironment env, IDataProtectionProvider keys)
    {
        private readonly IDataProtector protector = keys.CreateProtector("SmartHR.Work.Notes.v1");
        private string Folder(int id) => Path.Combine(env.ContentRootPath, "App_Data", "Work", id.ToString());
        public void Add(WorkNote note)
        {
            var dir = Folder(note.To);
            Directory.CreateDirectory(dir);
            var file = Path.Combine(dir, Guid.NewGuid().ToString("N"));
            File.WriteAllText(file + ".tmp", protector.Protect(JsonSerializer.Serialize(note)));
            File.Move(file + ".tmp", file + ".note");
        }
        public WorkNote[] Read(int id)
        {
            var dir = Folder(id);
            if (!Directory.Exists(dir)) return Array.Empty<WorkNote>();
            var items = new List<WorkNote>();
            foreach (var path in Directory.EnumerateFiles(dir, "*.note"))
            {
                try
                {
                    var json = protector.Unprotect(File.ReadAllText(path));
                    var message = JsonSerializer.Deserialize<WorkNote>(json);
                    if (message != null && message.To == id) items.Add(message);
                }
                catch (Exception error) when (error is System.Security.Cryptography.CryptographicException
                    or JsonException or IOException)
                {
                    System.Diagnostics.Trace.TraceWarning("Unreadable SmartHR note for {0}: {1}",
                        id, error.GetType().Name);
                }
            }
            return items.OrderByDescending(n => n.At).ToArray();
        }
    }

    public record Person(int Id, string Code, string Name, string Title, string Department, string Status,
        string? Email, decimal? Salary, int DepartmentId, int? ManagerId, int Level, int Absent, string? Risk);
    public record Decision(int Id, string Name, string Title, string? Details, string Manager, string Hr, string? Note);
    public record Board(bool HR, string Name, List<Person> Staff, List<Decision> Requests,
        Dictionary<int, string> Departments, Dictionary<int, string> Managers, WorkNote[] Inbox);

    public sealed class StaffProfileInput
    {
        [Required, StringLength(150)] public string Name { get; set; } = "";
        [Required, StringLength(100)] public string Title { get; set; } = "";
        [Required, EmailAddress, StringLength(150)] public string Email { get; set; } = "";
        [Range(typeof(decimal), "0", "99999999.99")] public decimal? Salary { get; set; }
        public int Department { get; set; }
        public int Manager { get; set; }
    }

    [AutoValidateAntiforgeryToken]
    [ResponseCache(NoStore = true, Location = ResponseCacheLocation.None)]
    public sealed class MultiRoleController : Controller
    {
        private readonly IMultiRoleService _service;
        private readonly IDashboardService _dashboard;
        private readonly AppDbContext db;
        private readonly WorkNotes notes;
        private DbEmployee Me = null!;

        public MultiRoleController(IMultiRoleService service, AppDbContext db,
            IDashboardService dashboard, IWebHostEnvironment env, IDataProtectionProvider keys)
        {
            _service = service;
            this.db = db;
            _dashboard = dashboard;
            notes = new WorkNotes(env, keys);
        }

        private IActionResult LoginAgain()
        {
            HttpContext.Session.Clear();
            return RedirectToAction("PublicHome", "Dashboard", new { }, "portals");
        }

        private IActionResult? CheckAccess(string requiredRole, bool readOnly = false)
        {
            var session = _dashboard.BindSession(HttpContext.Session);
            if (!session.IsAuthenticated) return LoginAgain();
            if (session.Role != requiredRole && !(readOnly && session.Role == "Admin"))
                return StatusCode(403, "ليس لديك صلاحية لهذا الإجراء.");

            var code = HttpContext.Session.GetString("SmartHR_Identifier");
            var actor = db.Employees.AsNoTracking()
                .SingleOrDefault(e => e.EmployeeCode == code && e.Status == "Active");
            if (actor == null || MultiRoles.Key(actor.Role) != session.Role) return LoginAgain();
            Me = actor;
            ViewBag.ReadOnly = session.Role == "Admin";
            return null;
        }

        [HttpGet]
        public IActionResult PublicVisitor() => RedirectToAction("PublicHome", "Dashboard");

        [HttpGet]
        public IActionResult Employee()
        {
            var denied = CheckAccess("Employee", true);
            if (denied != null) return denied;
            var model = _service.BuildEmployeeDashboard(Me.EmployeeCode);
            if (model == null) return LoginAgain();
            var inbox = notes.Read(Me.EmployeeId);
            ViewBag.Inbox = inbox;
            model.Achievements = inbox.Where(n => n.Kind == "إنجاز")
                .Select(n => new EmployeeAchievementItem
                {
                    Title = n.Body,
                    Description = "أضيف بواسطة " + n.From,
                    AchievedAt = n.At.UtcDateTime
                }).ToList();
            return View(model);
        }

        [HttpGet]
        public IActionResult Manager()
        {
            var denied = CheckAccess("Manager", true);
            if (denied != null) return denied;
            var model = _service.BuildManagerDashboard(Me.EmployeeCode);
            if (model == null) return LoginAgain();
            var risk = RiskSet.Load(db, Me.EmployeeId);
            ViewBag.Work = BuildBoard(false, risk);
            return View(model);
        }

        [HttpGet]
        public IActionResult HR()
        {
            var denied = CheckAccess("HR", true);
            if (denied != null) return denied;
            var risk = _service is MultiRoleService service ? service.CompanyRisk : RiskSet.Load(db, null);
            var stability = _dashboard.CalculateHrStability(risk);
            ViewBag.HrStability = stability;

            if (MultiRoles.Key(Me.Role) == "HR")
            {
                ViewBag.DepartureRisk = risk.Summary;
                var cases = risk.Rows.Where(RiskSet.IsHigh)
                    .OrderByDescending(RiskSet.Percent).ThenBy(p => p.EmployeeId).ToList();
                var ids = cases.Select(p => p.EmployeeId).ToList();
                var names = ids.Count == 0 ? new Dictionary<int, string>() :
                    db.Employees.AsNoTracking()
                        .Where(e => e.Status == "Active" && ids.Contains(e.EmployeeId))
                        .ToDictionary(e => e.EmployeeId, e => e.FullName);
                ViewBag.HrRiskReasons = cases.Where(p => names.ContainsKey(p.EmployeeId))
                    .Select(p => new HrRiskReason(names[p.EmployeeId], Math.Round(RiskSet.Percent(p), 1),
                        string.IsNullOrWhiteSpace(p.PrimaryReason) ? "السبب غير متوفر" : p.PrimaryReason.Trim()))
                    .ToArray();
            }
            ViewBag.AdminEdit = MultiRoles.Key(Me.Role) == "Admin";
            ViewBag.Work = BuildBoard(true, risk);
            ViewBag.EstimatedTurnoverCost = true;
            ViewBag.HasPredictions = risk.Summary.Measured > 0;
            return View(_service.BuildHrDashboard());
        }

        private IActionResult Back(bool hr, string message)
        {
            TempData["WorkResult"] = message;
            return RedirectToAction(hr ? nameof(HR) : nameof(Manager));
        }
        private IQueryable<DbEmployee> Team(bool hr)
        {
            var id = Me.EmployeeId;
            return db.Employees.Where(e => e.EmployeeId != id && (hr || (e.ManagerId == id && e.Status == "Active")));
        }
        private IQueryable<DbRequest> Requests(bool hr)
        {
            var staff = Team(hr);
            return db.EmployeeRequests.Where(r => r.RequestType != "AnonymousReport" &&
                staff.Any(e => e.EmployeeId == r.EmployeeId) && (!hr || r.ManagerStatus == "Approved"));
        }
        private Board BuildBoard(bool hr, RiskSet risk)
        {
            var levels = risk.Rows.ToDictionary(p => p.EmployeeId, p => RiskSet.IsHigh(p) ? "High" : p.RiskLevel);
            var showPay = hr && MultiRoles.Key(Me.Role) == "HR";
            var start = new DateTime(DateTime.Today.Year, DateTime.Today.Month, 1);
            var end = DateTime.Today.AddDays(1);
            var source = Team(hr).AsNoTracking();
            var people = source.OrderBy(e => e.FullName).Select(e => new {
                e.EmployeeId,
                e.EmployeeCode,
                e.FullName,
                e.JobTitle,
                e.Status,
                e.Role,
                e.DepartmentId,
                e.ManagerId,
                e.JobLevel,
                Department = e.Department == null ? "" : e.Department.DepartmentName,
                Email = showPay ? e.Email : null,
                Salary = showPay ? (decimal?)e.CurrentSalary : null
            }).ToList();
            var absences = db.Attendances.AsNoTracking().Where(a => a.IsAbsent && source.Any(e => e.EmployeeId == a.EmployeeId))
                .Select(a => new { a.EmployeeId, a.WorkDate }).ToList()
                .Where(a => InMonth(a.WorkDate, start, end)).ToLookup(a => a.EmployeeId);
            var staff = people.Where(e => MultiRoles.Key(e.Role) == "Employee" && (e.Status is "Active" or "Inactive"))
                .Select(e => new Person(e.EmployeeId, e.EmployeeCode, e.FullName, e.JobTitle, e.Department, e.Status, e.Email,
                  e.Salary, e.DepartmentId, e.ManagerId, e.JobLevel, absences[e.EmployeeId].Count(), levels.TryGetValue(e.EmployeeId, out var level) ? level : null)).ToList();
            var req = (from r in Requests(hr).AsNoTracking()
                       join e in source on r.EmployeeId equals (int?)e.EmployeeId
                       orderby r.CreatedAt descending
                       select new Decision(r.RequestId, e.FullName, r.Title, r.Description, r.ManagerStatus, r.HRStatus, r.ManagerNote)).ToList();
            var managers = hr ? people.Where(e => MultiRoles.Key(e.Role) == "Manager" && e.Status == "Active")
                .ToDictionary(e => e.EmployeeId, e => e.FullName + " · " + e.EmployeeCode) : new Dictionary<int, string>();
            if (hr)
                ViewBag.ManagerDepartments = people.Where(e => managers.ContainsKey(e.EmployeeId))
                    .ToDictionary(e => e.EmployeeId, e => e.DepartmentId);
            return new Board(hr, Me.FullName, staff, req,
                hr ? db.Departments.ToDictionary(d => d.DepartmentId, d => d.DepartmentName) : new(), managers, notes.Read(Me.EmployeeId));
        }
        private static bool InMonth(object? value, DateTime from, DateTime to)
        {
            var day = value switch { DateOnly d => d.ToDateTime(TimeOnly.MinValue), DateTime t => t, _ => DateTime.MinValue };
            return day >= from && day < to;
        }

        [HttpPost]
        public IActionResult Decide(int id, bool hr, string choice, string? note)
        {
            var denied = CheckAccess(hr ? "HR" : "Manager");
            if (denied != null) return denied;
            if (!ModelState.IsValid || choice is not ("Approved" or "Rejected")) return BadRequest();
            var result = _dashboard.DecideRequest(id, choice == "Approved", note);
            if (!result.Success) return Conflict(result.Message);
            return Back(hr, result.Message);
        }

        private DbEmployee? Target(int id)
        {
            var e = Team(true).SingleOrDefault(e => e.EmployeeId == id);
            return e != null && MultiRoles.Key(e.Role) == "Employee" && (e.Status == "Active" || e.Status == "Inactive") ? e : null;
        }
        private void Today(DbEmployee e, string property)
        {
            var prop = db.Entry(e).Property(property);
            var type = Nullable.GetUnderlyingType(prop.Metadata.ClrType) ?? prop.Metadata.ClrType;
            prop.CurrentValue = type == typeof(DateOnly) ? (object)DateOnly.FromDateTime(DateTime.Today) : DateTime.Today;
        }
        private IActionResult Save(string ok)
        {
            try { db.SaveChanges(); return Back(true, ok); }
            catch (DbUpdateException) { return Back(true, "تعذّر الحفظ. تحقق من القيود والحقول المطلوبة وعدم تكرار البيانات."); }
        }

        [HttpPost]
        public IActionResult AdminEdit([FromForm] int id, [FromForm] string? fullName, [FromForm] string? jobTitle)
        {
            var denied = CheckAccess("Admin");
            if (denied != null) return denied;
            var name = fullName?.Trim();
            var title = jobTitle?.Trim();
            if (!ModelState.IsValid || id <= 0 || string.IsNullOrWhiteSpace(name) || name.Length > 150 ||
                string.IsNullOrWhiteSpace(title) || title.Length > 100)
                return Back(true, "تحقق من الاسم والمسمى الوظيفي.");
            var employee = Target(id);
            if (employee == null) return StatusCode(403);
            if (employee.FullName != name && db.Employees.Any(x => x.EmployeeId != id &&
                (x.EmployeeCode == name || x.Email == name || x.FullName == name)))
                return Back(true, "الاسم مستخدم في حساب آخر.");
            employee.FullName = name;
            employee.JobTitle = title;
            return Save("تم تحديث اسم الموظف والمسمى الوظيفي.");
        }

        [HttpPost]
        public IActionResult ProfileChange([FromForm] int id, [FromForm] StaffProfileInput input, bool promote = false)
        {
            var denied = CheckAccess("HR");
            if (denied != null) return denied;

            if (!Request.HasFormContentType || Request.Form["id"].Count != 1 || id <= 0)
                return BadRequest("اختر موظفًا موجودًا لتعديل بياناته.");

            var employee = Target(id);
            if (employee == null) return StatusCode(403);

            if (input == null || !ModelState.IsValid || input.Salary is not decimal salary ||
                decimal.Round(salary, 2) != salary ||
                !db.Departments.Any(d => d.DepartmentId == input.Department) ||
                MultiRoles.Key(db.Employees.Where(e => e.EmployeeId == input.Manager && e.Status == "Active")
                    .Select(e => e.Role).SingleOrDefault()) != "Manager")
                return Back(true, "تحقق من الحقول والراتب والمدير والقسم.");

            var email = input.Email.Trim();
            var name = input.Name.Trim();
            if (db.Employees.Any(e => e.EmployeeId != id &&
                (e.Email == email || e.EmployeeCode == email || e.FullName == email ||
                 e.EmployeeCode == name || e.Email == name)))
                return Back(true, "البريد أو الاسم يتعارض مع معرّف حساب آخر.");

            if (promote)
            {
                if (employee.Status != "Active") return Back(true, "فعّل الحساب قبل الترقية.");
                employee.JobLevel++;
                Today(employee, "LastPromotionDate");
            }

            employee.FullName = name;
            employee.Email = email;
            employee.JobTitle = input.Title.Trim();
            employee.CurrentSalary = salary;
            employee.DepartmentId = input.Department;
            employee.ManagerId = input.Manager;
            return Save("تم حفظ ملف الموظف.");
        }

        [HttpPost]
        public IActionResult Account(int id, string state)
        {
            var denied = CheckAccess("HR");
            if (denied != null) return denied;
            if (id <= 0 || !ModelState.IsValid || state is not ("Active" or "Inactive"))
                return BadRequest("يمكن فقط تعطيل حساب موظف موجود أو إعادة تفعيله.");

            var e = Target(id);
            if (e == null) return StatusCode(403);
            if (state == "Inactive" && db.EmployeeRequests.Any(r => r.EmployeeId == id && r.RequestType != "AnonymousReport" &&
                r.HRStatus == "Pending" && r.ManagerStatus != "Rejected")) return Back(true, "احسم طلبات الموظف المفتوحة أولاً.");
            e.Status = state;
            return Save("تم تحديث حالة الحساب.");
        }

        [HttpPost]
        public IActionResult Send(int id, bool hr, string kind, string body, int? score)
        {
            var denied = CheckAccess(hr ? "HR" : "Manager");
            if (denied != null) return denied;
            if (!ModelState.IsValid || string.IsNullOrWhiteSpace(body) || body.Length > 500 ||
               !(hr ? kind is "تنبيه" or "إنجاز" : kind is "تنبيه" or "تقييم") ||
               (kind == "تقييم" && score is not (>= 1 and <= 5))) return BadRequest();
            var recipient = Team(hr).AsNoTracking().SingleOrDefault(e => e.EmployeeId == id && e.Status == "Active");
            if (recipient == null || !(MultiRoles.Key(recipient.Role) == "Employee" ||
                (hr && kind == "تنبيه" && MultiRoles.Key(recipient.Role) == "Manager"))) return StatusCode(403);
            notes.Add(new WorkNote(id, Me.FullName, kind, (kind == "تقييم" ? score + "/5 · " : "") + body.Trim(), DateTimeOffset.UtcNow));
            return Back(hr, "تمت الإضافة إلى صندوق المستلم.");
        }
    }
}
