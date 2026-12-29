using Microsoft.AspNetCore.DataProtection;
using Microsoft.AspNetCore.Hosting;
using Microsoft.AspNetCore.Http;
using Microsoft.AspNetCore.Mvc;
using Microsoft.EntityFrameworkCore;
using SmartHR.Data;
using SmartHR.Models;
using SmartHR_Platform.Models;
using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Text;
using System.Threading.Tasks;
using DbRequest = SmartHR.Models.EmployeeRequest;
using EmployeeRequest = SmartHR_Platform.Models.EmployeeRequest;

namespace SmartHR_Platform.Controllers
{
    public record RecentDecisionItem(
        int RequestId,
        string EmployeeName,
        string Decision,
        string Note,
        string TimeText
    );

    public record BulkApproveRequest(
        List<int> Ids,
        string? Note
    );

    public record SupportTicketItem(
        string TicketNo,
        string Category,
        string Priority,
        string Summary,
        string Status,
        string CreatedAtText,
        string? DecisionReason = null,
        string? DecisionAtText = null
    );

    public record DepartmentStabilityItem(
        int DepartmentId,
        string Name,
        string Stability,
        string Risk,
        string Criteria
    );

    public record HighRiskEmployeeItem(
        int EmployeeId,
        string EmployeeName,
        string Department,
        string RiskLevel,
        double RiskProbability,
        string Summary,
        string UpdatedAtText
    );

    public sealed record DepartureRisk(string Scope, int Active, int Measured, int High, int Medium = 0);

    public sealed record HrStabilityMetrics(
        double Score,
        string Level,
        bool HasEnoughData,
        int TotalEmployees,
        int TotalRequests,
        double ApprovalRate,
        double RejectionRate,
        double RaiseApprovalRate,
        int HighRiskCount,
        int MeasuredRiskCount
    );

    public sealed class RiskSet
    {
        public List<AttritionPrediction> Rows { get; }
        public DepartureRisk Summary { get; }

        private RiskSet(string scope, int active, List<AttritionPrediction> rows)
        {
            Rows = rows;
            Summary = new DepartureRisk(scope, active, rows.Count, rows.Count(IsHigh), rows.Count(IsMedium));
        }

        public static double Percent(AttritionPrediction prediction) =>
            DashboardService.NormalizeRiskPercent((double)prediction.RiskProbability);

        public static bool IsHigh(AttritionPrediction prediction)
        {
            var label = prediction.RiskLevel?.Trim() ?? "";
            return label.Equals("high", StringComparison.OrdinalIgnoreCase)
                || label.Contains("مرتفع") || label.Contains("عالي") || Percent(prediction) >= 70;
        }

        public static bool IsMedium(AttritionPrediction prediction)
        {
            if (IsHigh(prediction)) return false;
            var label = prediction.RiskLevel?.Trim() ?? "";
            var pct = Percent(prediction);
            return label.Equals("medium", StringComparison.OrdinalIgnoreCase)
                || label.Equals("moderate", StringComparison.OrdinalIgnoreCase)
                || label.Contains("متوسط")
                || (pct >= 40 && pct < 70);
        }

        public static RiskSet Load(AppDbContext db, int? directManagerId)
        {
            var people = db.Employees.AsNoTracking().Where(e => e.Status == "Active");
            if (directManagerId.HasValue)
            {
                int id = directManagerId.Value;
                people = people.Where(e => e.ManagerId == id && e.EmployeeId != id);
            }
            // One row per active person, including people without a current prediction.
            var pairs = (from e in people
                         join p in db.AttritionPredictions.AsNoTracking().Where(p => p.IsLatest)
                         on e.EmployeeId equals p.EmployeeId into matches
                         from p in matches.DefaultIfEmpty()
                         select new { e.EmployeeId, Prediction = p }).ToList();
            var groups = pairs.GroupBy(x => x.EmployeeId).ToList();
            var rows = groups.Select(g => g.Select(x => x.Prediction).OfType<AttritionPrediction>()
                    .OrderByDescending(p => p.PredictionDate).ThenByDescending(p => p.PredictionId).FirstOrDefault())
                .OfType<AttritionPrediction>().ToList();
            return new RiskSet(directManagerId.HasValue ? "فريقي المباشر" : "الشركة", groups.Count, rows);
        }
    }

    public record DashboardViewData(
        string CurrentRole,
        string CurrentEmployeeName,
        int CompanySatisfactionScore,
        bool IsManagerSatisfied,
        string ManagerFeedbackSummary,
        bool CanViewCompanyAnalytics,
        bool CanViewAuditTrail,
        List<EmployeeRequest> VisibleRequests,
        List<EmployeeRequest> AllRequestsForHistory,
        List<RecentDecisionItem> RecentDecisions,
        int PendingCount,
        int ApprovedCount,
        int RejectedCount,
        int AnonymousCount,
        List<AuditLogEntry> AuditLogs,
        List<SupportTicketItem> SupportTickets,
        List<DepartmentStabilityItem> DepartmentStabilities,
        List<HighRiskEmployeeItem> HighRiskEmployees
    )
    {
        public DepartureRisk? Risk { get; init; }
        public bool TicketReadError { get; init; }
        public string? RequestRoute { get; init; }
        public HrStabilityMetrics? Stability { get; init; }
    }

    public interface IDashboardService
    {
        (bool IsAuthenticated, string Role, string UserName) BindSession(ISession session, string? loginIdentifier = null);
        (string? Key, string? Name) Attachment(int id);
        DashboardViewData GetDashboardData(string role, string employeeName);
        HrStabilityMetrics CalculateHrStability(RiskSet? preloadedRisk = null);
        HrStabilityMetrics CalculateStability(RiskSet? preloadedRisk = null);
        Task SubmitRequestAsync(EmployeeRequest model, IFormFile? attachmentFile, bool isAnonymous, string contentRootPath);
        bool EditRequest(int id, string? details, DateTime? startDate, DateTime? endDate, string? exitTime, decimal? advanceAmount, decimal? currentSalary, decimal? requestedRaiseAmount);
        bool CancelRequest(int id);
        (bool Success, string Message, object? Payload) DecideRequest(int id, bool isApproved, string? managerNote);
        (bool Success, string Message, object? Payload) BulkApprove(BulkApproveRequest? payload);
        (bool Success, string Message, SupportTicketItem? Ticket) SubmitSupportTicket(string? category, string? priority, string? description, string? queryEmployeeName, string? identityName);
        (bool Success, string Message, SupportTicketItem? Ticket) DecideSupportTicket(string? ticketNo, bool isApproved, string? reason, string? performedBy);
        byte[] BuildExecutiveReportBytes();
    }

    public class DashboardService : IDashboardService
    {
        private readonly AppDbContext _dbContext;
        // DashboardService is scoped to one HTTP request.
        private Employee? _actor;
        private string _role = "";
        private Employee Actor => _actor ?? throw new UnauthorizedAccessException();

        public (bool IsAuthenticated, string Role, string UserName) BindSession(ISession session, string? loginIdentifier = null)
        {
            var code = session.GetString("SmartHR_Identifier");
            var role = session.GetString("SmartHR_Role");
            _actor = null;
            _role = "";
            if (string.IsNullOrWhiteSpace(code) || string.IsNullOrWhiteSpace(role))
                return (false, "", "");

            var row = _dbContext.Employees.AsNoTracking()
                .SingleOrDefault(e => e.EmployeeCode == code && e.Status == "Active");
            string actual = row?.Role?.Trim().ToLowerInvariant() switch
            {
                "admin" or "administrator" or "مدير النظام" => "Admin",
                "manager" or "مدير مباشر" or "مدير" => "Manager",
                "hr" or "human resources" or "موارد بشرية" => "HR",
                "employee" or "موظف" => "Employee",
                _ => ""
            };
            if (loginIdentifier != null && row != null)
            {
                string login = loginIdentifier.Trim();
                if (login.Length == 0 || !(row.EmployeeCode.Equals(login, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(row.Email, login, StringComparison.OrdinalIgnoreCase) ||
                    string.Equals(row.FullName, login, StringComparison.OrdinalIgnoreCase)))
                {
                    session.Clear();
                    return (false, "", "");
                }
            }
            if (row == null || actual == "" || role != actual ||
                string.IsNullOrWhiteSpace(row.FullName))
            {
                session.Clear();
                return (false, "", "");
            }

            _actor = row;
            _role = actual;
            session.SetString("SmartHR_UserName", row.FullName);
            return (true, actual, row.FullName);
        }

        private IQueryable<DbRequest> ScopedRequests()
        {
            if (_actor == null) return _dbContext.EmployeeRequests.Where(r => false);
            var id = Actor.EmployeeId;
            var all = _dbContext.EmployeeRequests.AsNoTracking();
            var named = all.Where(r => r.EmployeeId != null && r.RequestType != "AnonymousReport");
            return _role switch
            {
                "Employee" => named.Where(r => r.EmployeeId == id),
                "Manager" => named.Where(r => r.EmployeeId != id &&
                    _dbContext.Employees.Any(e => e.EmployeeId == r.EmployeeId &&
                        e.ManagerId == id && e.Status == "Active")),
                "HR" => all.Where(r => r.RequestType == "AnonymousReport" ||
                    (r.EmployeeId != null && r.EmployeeId != id && r.ManagerStatus == "Approved")),
                "Admin" => named,
                _ => all.Where(r => false)
            };
        }

        public (string? Key, string? Name) Attachment(int id)
        {
            var item = ScopedRequests().Where(r => r.RequestId == id)
                .Select(r => new { r.AttachmentPath, r.AttachmentName }).SingleOrDefault();
            return (item?.AttachmentPath, item?.AttachmentName);
        }


        private static readonly object _syncLock = new();

        private static readonly List<AuditLogEntry> _auditLogs =
        [
            new AuditLogEntry
            {
                Id = 1,
                Action = "تسجيل دخول النظام",
                PerformedBy = "System Admin",
                Timestamp = DateTime.Now.AddMinutes(-45),
                Details = "دخول ناجح إلى لوحة التحكم المؤسسية"
            },
            new AuditLogEntry
            {
                Id = 2,
                Action = "ربط قاعدة البيانات",
                PerformedBy = "النظام",
                Timestamp = DateTime.Now.AddMinutes(-10),
                Details = "تفعيل الاتصال بقاعدة HR_SmartAnalyticsDB عبر Entity Framework Core"
            }
        ];

        private sealed record StoredTicket(int OwnerId, SupportTicketItem Item);
        private readonly IDataProtector _ticketProtector;
        private readonly string _ticketFolder;
        private bool _ticketReadError;

        public DashboardService(AppDbContext dbContext, IWebHostEnvironment env, IDataProtectionProvider keys)
        {
            _dbContext = dbContext;
            _ticketFolder = Path.Combine(env.ContentRootPath, "App_Data", "SupportTickets");
            _ticketProtector = keys.CreateProtector("SmartHR.SupportTickets.v1");
        }

        private static bool StorageError(Exception e) => e is IOException or UnauthorizedAccessException
            or System.Security.Cryptography.CryptographicException or System.Text.Json.JsonException or FormatException;

        private List<StoredTicket> ReadTickets()
        {
            var tickets = new List<StoredTicket>();
            try
            {
                Directory.CreateDirectory(_ticketFolder);
                foreach (var path in Directory.EnumerateFiles(_ticketFolder, "*.ticket"))
                {
                    try
                    {
                        var json = _ticketProtector.Unprotect(File.ReadAllText(path));
                        var entry = System.Text.Json.JsonSerializer.Deserialize<StoredTicket>(json);
                        if (entry?.Item != null && entry.Item.TicketNo + ".ticket" == Path.GetFileName(path))
                            tickets.Add(entry);
                        else _ticketReadError = true;
                    }
                    catch (Exception ex) when (StorageError(ex)) { _ticketReadError = true; }
                }
            }
            catch (Exception ex) when (StorageError(ex)) { _ticketReadError = true; }
            return tickets.OrderByDescending(x => x.Item.TicketNo, StringComparer.Ordinal).ToList();
        }

        private bool SaveTicket(StoredTicket entry, bool update)
        {
            var path = Path.Combine(_ticketFolder, entry.Item.TicketNo + ".ticket");
            var temp = path + "." + Guid.NewGuid().ToString("N") + ".tmp";
            try
            {
                Directory.CreateDirectory(_ticketFolder);
                File.WriteAllText(temp, _ticketProtector.Protect(System.Text.Json.JsonSerializer.Serialize(entry)));
                File.Move(temp, path, update);
                return true;
            }
            catch (Exception ex) when (StorageError(ex))
            {
                try { File.Delete(temp); } catch (Exception cleanup) when (StorageError(cleanup)) { }
                return false;
            }
        }

        private static int GetNextAuditIdLocked() =>
            _auditLogs.Count > 0 ? _auditLogs.Max(a => a.Id) + 1 : 1;

        private static string TryRepairUtf8Latin1Mojibake(string text)
        {
            try
            {
                var latin1 = Encoding.GetEncoding("ISO-8859-1");
                bool hasArabicBefore = text.Any(c => c is >= '\u0600' and <= '\u06FF');
                if (hasArabicBefore)
                    return text;

                byte[] rawBytes = latin1.GetBytes(text);
                string decoded = Encoding.UTF8.GetString(rawBytes);
                bool hasArabicAfter = decoded.Any(c => c is >= '\u0600' and <= '\u06FF');
                if (hasArabicAfter && !decoded.Contains('\uFFFD'))
                    return decoded;
            }
            catch
            {
                // تجاهل في حال عدم إمكانية فك الترميز
            }

            return text;
        }

        private static bool LooksCorruptedArabic(string text)
        {
            if (string.IsNullOrWhiteSpace(text))
                return true;

            if (text.Contains("مŠ") || text.Contains("م\u0640") || text.Contains('\uFFFD') || (text.Contains("؟") && text.Contains("م")))
                return true;

            string[] badFragments = ["نؤم", "ءنŠم", "ءن", "ؤم", "Š", "050050", "0050"];
            if (badFragments.Any(f => text.Contains(f, StringComparison.OrdinalIgnoreCase)))
                return true;

            if (text.Count(c => c == 'م') >= 4 && (text.Contains('…') || text.Contains("...")))
                return true;

            int zeroFiftyCount = 0;
            int idx = 0;
            while ((idx = text.IndexOf("050", idx, StringComparison.Ordinal)) != -1)
            {
                zeroFiftyCount++;
                idx += 3;
            }

            if (zeroFiftyCount >= 2)
                return true;

            bool hasArabic = text.Any(c => c is >= '\u0600' and <= '\u06FF');
            if (hasArabic)
            {
                int weirdChars = text.Count(c =>
                    !(c is >= '\u0600' and <= '\u06FF') &&
                    !(c is >= '0' and <= '9') &&
                    !char.IsWhiteSpace(c) &&
                    c is not ('-' or '_' or '.' or ',' or '،' or ':' or '/' or '(' or ')' or '%' or '+' or '—' or '•'));

                if (weirdChars >= 2)
                    return true;
            }

            return false;
        }

        private static string SanitizeText(string? input, string fallback = "")
        {
            if (string.IsNullOrWhiteSpace(input))
                return fallback;

            string repaired = TryRepairUtf8Latin1Mojibake(input);

            string cleaned = new string(
                repaired
                    .Normalize(NormalizationForm.FormC)
                    .Where(c => !char.IsControl(c) && c != '\uFFFD')
                    .ToArray()
            ).Trim();

            if (string.IsNullOrWhiteSpace(cleaned) || LooksCorruptedArabic(cleaned))
                return fallback;

            return cleaned;
        }

        internal static double NormalizeRiskPercent(double rawValue)
        {
            if (double.IsNaN(rawValue) || double.IsInfinity(rawValue))
                return 0.0;

            double pct = rawValue <= 1.0 && rawValue >= 0.0
                ? rawValue * 100.0
                : rawValue;

            return Math.Clamp(pct, 0.0, 100.0);
        }

        private static RequestType MapDbTypeToUiType(string dbType) => dbType switch
        {
            "SalaryIncrease" => RequestType.SalaryRaise,
            "Complaint" => RequestType.Complaint,
            "AnonymousReport" => RequestType.AnonymousWhistleblowing,
            "ExitPermit" => RequestType.ExitPermission,
            "Advance" => RequestType.SalaryAdvance,
            _ => RequestType.AnnualLeave
        };

        private static string MapUiTypeToDbType(RequestType type, bool isAnonymous)
        {
            if (isAnonymous || type == RequestType.AnonymousWhistleblowing)
                return "AnonymousReport";

            return type switch
            {
                RequestType.SalaryRaise => "SalaryIncrease",
                RequestType.ExitPermission => "ExitPermit",
                RequestType.SalaryAdvance => "Advance",
                RequestType.Complaint => "Complaint",
                _ => "Leave"
            };
        }

        private static RequestStatus MapDbStatusesToUiStatus(string managerStatus, string hrStatus)
        {
            if (managerStatus == "Rejected" || hrStatus == "Rejected")
                return RequestStatus.Rejected;

            if (managerStatus == "Approved" && hrStatus == "Approved")
                return RequestStatus.Approved;

            return RequestStatus.Pending;
        }

        private static EmployeeRequest MapToUiRequest(DbRequest dbReq)
        {
            bool isAnon = dbReq.RequestType is "AnonymousReport" || dbReq.EmployeeId == null;
            string empName = isAnon
                ? "موظف مجهول (سري)"
                : SanitizeText(dbReq.Employee?.FullName, $"موظف #{dbReq.EmployeeId}");

            string deptName = isAnon
                ? "قسم محمي"
                : SanitizeText(dbReq.Employee?.Department?.DepartmentName, "غير محدد");

            string combinedNote = SanitizeText(dbReq.ManagerNote, string.Empty);
            if (string.IsNullOrWhiteSpace(combinedNote))
            {
                if (!string.IsNullOrWhiteSpace(dbReq.ManagerStatus) && dbReq.ManagerStatus != "Pending")
                    combinedNote = $"المدير: {dbReq.ManagerStatus}";

                if (!string.IsNullOrWhiteSpace(dbReq.HRStatus) && dbReq.HRStatus != "Pending")
                    combinedNote = string.IsNullOrWhiteSpace(combinedNote)
                        ? $"HR: {dbReq.HRStatus}"
                        : $"{combinedNote} | HR: {dbReq.HRStatus}";
            }

            string defaultDetails = isAnon
                ? "بلاغ سري مسجل للمراجعة من قبل الموارد البشرية."
                : "طلب إداري يحتاج إلى مراجعة ومتابعة.";

            return new EmployeeRequest
            {
                Id = dbReq.RequestId,
                EmployeeName = empName,
                Department = deptName,
                Type = MapDbTypeToUiType(dbReq.RequestType),
                Details = SanitizeText(dbReq.Description ?? dbReq.Title, defaultDetails),
                StartDate = dbReq.StartDate,
                EndDate = dbReq.EndDate,
                ExitTime = dbReq.ExitTime?.ToString(@"hh\:mm"),
                AdvanceAmount = dbReq.AdvanceAmount,
                CurrentSalary = dbReq.CurrentSalary ?? dbReq.Employee?.CurrentSalary,
                RequestedRaiseAmount = dbReq.RequestedRaiseAmount,
                AttachmentPath = dbReq.AttachmentPath,
                AttachmentName = dbReq.AttachmentName,
                CreatedAt = dbReq.CreatedAt,
                Status = MapDbStatusesToUiStatus(dbReq.ManagerStatus, dbReq.HRStatus),
                ManagerNote = combinedNote,
                IsAnonymous = isAnon
            };
        }

        private List<EmployeeRequest> LoadAllUiRequests()
        {
            var dbItems = ScopedRequests()
                .AsNoTracking()
                .Include(r => r.Employee)
                    .ThenInclude(e => e!.Department)
                .OrderByDescending(r => r.CreatedAt)
                .ThenByDescending(r => r.RequestId)
                .ToList();

            return dbItems.Select(row =>
            {
                var ui = MapToUiRequest(row);
                if (_role == "Manager")
                {
                    ui.CurrentSalary = null;
                    if (row.ManagerStatus == "Approved") ui.Status = RequestStatus.Approved;
                }
                if (ui.IsAnonymous) ui.CurrentSalary = null;
                if (!string.IsNullOrWhiteSpace(row.AttachmentPath))
                    ui.AttachmentPath = $"/Dashboard/DownloadAttachment/{row.RequestId}";
                return ui;
            }).ToList();
        }

        public HrStabilityMetrics CalculateStability(RiskSet? preloadedRisk = null)
            => CalculateHrStability(preloadedRisk);

        public HrStabilityMetrics CalculateHrStability(RiskSet? preloadedRisk = null)
        {
            var risk = preloadedRisk ?? RiskSet.Load(_dbContext, null);
            int totalEmployees = _dbContext.Employees.AsNoTracking().Count(e => e.Status == "Active");
            var requests = _dbContext.EmployeeRequests.AsNoTracking()
                .Where(r => r.RequestType != "AnonymousReport")
                .Select(r => new { r.RequestType, r.ManagerStatus, r.HRStatus })
                .ToList();

            int openTickets;
            lock (_syncLock)
            {
                openTickets = ReadTickets().Count(t => t.Item.Status is "مفتوحة" or "قيد المعالجة");
            }

            if (requests.Count == 0 && risk.Rows.Count == 0)
            {
                return new HrStabilityMetrics(100.0, "بانتظار بيانات كافية", false, totalEmployees, 0, 0, 0, 100, risk.Summary.High, 0);
            }

            int totalRequests = requests.Count;
            int approved = requests.Count(r => r.HRStatus == "Approved");
            int rejected = requests.Count(r => r.HRStatus == "Rejected" || r.ManagerStatus == "Rejected");
            int pending = Math.Max(0, totalRequests - approved - rejected);

            double approvalRate = totalRequests > 0 ? (double)approved / totalRequests * 100.0 : 100.0;
            double rejectionRate = totalRequests > 0 ? (double)rejected / totalRequests * 100.0 : 0.0;
            double pendingRatio = totalRequests > 0 ? (double)pending / totalRequests : 0.0;

            var raises = requests.Where(r => r.RequestType == "SalaryIncrease").ToList();
            double raiseApprovalRate = raises.Count == 0
                ? 100.0
                : (double)raises.Count(r => r.HRStatus == "Approved") / raises.Count * 100.0;

            double avgRiskPct = risk.Rows.Count > 0
                ? risk.Rows.Average(RiskSet.Percent)
                : 0.0;

            double retentionComponent = (100.0 - avgRiskPct) * 0.35;
            double approvalComponent = approvalRate * 0.25;
            double rejectionComponent = (100.0 - rejectionRate) * 0.20;
            double raiseComponent = raiseApprovalRate * 0.10;
            double ticketPressure = totalEmployees > 0 ? Math.Clamp((double)openTickets / totalEmployees, 0, 1) : 0;
            double opsComponent = ((1.0 - pendingRatio * 0.5) * (1.0 - ticketPressure)) * 100.0 * 0.10;

            double score = Math.Round(Math.Clamp(
                retentionComponent + approvalComponent + rejectionComponent + raiseComponent + opsComponent,
                0, 100), 1);

            string level = score switch
            {
                >= 85 => "ممتاز",
                >= 70 => "مستقر",
                >= 50 => "يحتاج متابعة",
                _ => "حرج"
            };

            return new HrStabilityMetrics(
                score, level, true, totalEmployees, totalRequests,
                Math.Round(approvalRate, 1), Math.Round(rejectionRate, 1), Math.Round(raiseApprovalRate, 1),
                risk.Summary.High, risk.Summary.Measured);
        }

        private List<DepartmentStabilityItem> BuildDepartmentStabilities(List<AttritionPrediction> latestPredictions)
        {
            var departments = _dbContext.Departments
                .AsNoTracking()
                .OrderBy(d => d.DepartmentId)
                .ToList();

            var employees = _dbContext.Employees
                .AsNoTracking()
                .ToList();

            if (departments.Count == 0)
            {
                return
                [
                    new DepartmentStabilityItem(1, "تطوير البرمجيات", "91%", "مستقر", "التزام المهام 94% + استقرار الفريق 89%"),
                    new DepartmentStabilityItem(2, "المبيعات", "79%", "متوسط", "تحقيق الأهداف الفصلية 81% + معدل دوران متوسط"),
                    new DepartmentStabilityItem(3, "العمليات", "88%", "مستقر", "زمن إنجاز العمليات SLA 90% + انضباط عالٍ"),
                    new DepartmentStabilityItem(4, "الدعم الفني", "76%", "يحتاج متابعة", "ضغط المناوبات المسائية + سرعة إغلاق التذاكر")
                ];
            }

            var items = new List<DepartmentStabilityItem>();
            foreach (var dept in departments)
            {
                var deptEmpIds = employees
                    .Where(e => e.DepartmentId == dept.DepartmentId)
                    .Select(e => e.EmployeeId)
                    .ToHashSet();

                var deptPreds = latestPredictions
                    .Where(p => deptEmpIds.Contains(p.EmployeeId))
                    .ToList();

                string deptName = SanitizeText(dept.DepartmentName, $"قسم #{dept.DepartmentId}");

                if (deptPreds.Count > 0)
                {
                    double avgRiskPct = deptPreds.Average(p => NormalizeRiskPercent((double)p.RiskProbability));
                    int stabilityPct = Math.Clamp((int)Math.Round(100.0 - avgRiskPct), 10, 99);
                    string riskLabel = stabilityPct >= 85 ? "مستقر" : (stabilityPct >= 75 ? "متوسط" : "يحتاج متابعة");
                    string criteria = $"مبني على {deptPreds.Count} تقييم خطر أحدث (متوسط الخطورة {avgRiskPct:0.#}%)";

                    items.Add(new DepartmentStabilityItem(
                        dept.DepartmentId,
                        deptName,
                        $"{stabilityPct}%",
                        riskLabel,
                        criteria
                    ));
                }
                else
                {
                    items.Add(new DepartmentStabilityItem(
                        dept.DepartmentId,
                        deptName,
                        "—",
                        "لا توجد بيانات",
                        "لا توجد تنبؤات خطر حديثة مسجلة لهذا القسم"
                    ));
                }
            }

            return items;
        }

        private List<HighRiskEmployeeItem> BuildHighRiskEmployees(List<AttritionPrediction> latestPredictions)
        {
            var high = latestPredictions.Where(RiskSet.IsHigh).ToList();
            if (high.Count == 0) return new List<HighRiskEmployeeItem>();
            var ids = high.Select(p => p.EmployeeId).ToList();
            var empLookup = _dbContext.Employees.AsNoTracking()
                .Where(e => ids.Contains(e.EmployeeId))
                .Include(e => e.Department).ToDictionary(e => e.EmployeeId);

            return high
                .OrderByDescending(p => NormalizeRiskPercent((double)p.RiskProbability))
                .ThenBy(p => p.EmployeeId)
                .Select(p =>
                {
                    empLookup.TryGetValue(p.EmployeeId, out var emp);
                    string empName = SanitizeText(emp?.FullName, $"موظف #{p.EmployeeId}");
                    string deptName = SanitizeText(emp?.Department?.DepartmentName, "غير محدد");
                    double pct = Math.Round(NormalizeRiskPercent((double)p.RiskProbability), 1);
                    string levelText = "مرتفع";

                    return new HighRiskEmployeeItem(
                        p.EmployeeId,
                        empName,
                        deptName,
                        levelText,
                        pct,
                        $"احتمالية تسرب/خطر مرتفعة ({pct:0.#}%) — يتطلب متابعة استبقاء من الموارد البشرية.",
                        DateTime.Now.ToString("yyyy-MM-dd HH:mm")
                    );
                })
                .ToList();
        }

        private string? DescribeRequestRoute()
        {
            if (_role != "Employee") return null;
            var managerId = Actor.ManagerId;
            if (managerId == null || managerId == Actor.EmployeeId)
                return "لا يوجد مدير مباشر مرتبط بحسابك بشكل صحيح. راجع الموارد البشرية حتى تظهر طلباتك للمدير.";
            var manager = _dbContext.Employees.AsNoTracking()
                .Where(e => e.EmployeeId == managerId && e.Status == "Active")
                .Select(e => new { e.FullName, e.Role }).SingleOrDefault();
            if (manager == null || SmartHR.Controllers.MultiRoles.Key(manager.Role) != "Manager")
                return "حساب المدير المرتبط بك غير متاح للمراجعة. اطلب من الموارد البشرية التحقق من المدير المباشر.";
            return $"المدير المباشر لمراجعة طلباتك: {manager.FullName}";
        }

        public DashboardViewData GetDashboardData(string role, string employeeName)
        {
            var normalizedRole = _role;
            var normalizedName = _actor?.FullName ?? "";
            bool canViewCompanyAnalytics = _role == "HR";
            bool canViewAuditTrail = _role == "Admin";
            var requestRoute = DescribeRequestRoute();
            var allUiRequests = LoadAllUiRequests();
            var actorId = _actor?.EmployeeId ?? -1;
            var risk = _role switch
            {
                "Manager" => RiskSet.Load(_dbContext, actorId),
                "HR" => RiskSet.Load(_dbContext, null),
                _ => null
            };
            var stability = _role == "HR" ? CalculateHrStability(risk) : null;
            var latestPredictions = risk?.Rows ?? new List<AttritionPrediction>();

            int satisfactionScore = 0;
            if (stability != null && stability.HasEnoughData)
            {
                satisfactionScore = (int)Math.Round(stability.Score);
            }
            else if (latestPredictions.Count > 0)
            {
                var avgRiskPct = latestPredictions.Average(p => NormalizeRiskPercent((double)p.RiskProbability));
                satisfactionScore = Math.Clamp((int)Math.Round(100.0 - avgRiskPct), 10, 99);
            }

            var departmentStabilities = canViewCompanyAnalytics
                ? BuildDepartmentStabilities(latestPredictions) : new List<DepartmentStabilityItem>();
            var highRiskEmployees = latestPredictions.Count == 0 ? new List<HighRiskEmployeeItem>() : BuildHighRiskEmployees(latestPredictions);
            var visibleRequests = normalizedRole == "Admin" ? new List<EmployeeRequest>() : allUiRequests;

            var allRequestsForHistory = allUiRequests.Where(r => !r.IsAnonymous).ToList();

            var recentDecisions = ScopedRequests()
                .AsNoTracking()
                .Include(r => r.Employee)
                .Where(r => r.RequestType != "AnonymousReport" && (r.ManagerStatus != "Pending" || r.HRStatus != "Pending"))
                .OrderByDescending(r => r.CreatedAt)
                .Take(8)
                .ToList()
                .Select(r =>
                {
                    string decision = (r.ManagerStatus == "Rejected" || r.HRStatus == "Rejected") ? "مرفوض"
                        : (r.ManagerStatus == "Approved" && r.HRStatus == "Approved") ? "مقبول نهائياً"
                        : "مقبول من المدير";

                    string note = string.IsNullOrWhiteSpace(r.ManagerNote)
                        ? $"المدير: {r.ManagerStatus} | HR: {r.HRStatus}"
                        : SanitizeText(r.ManagerNote, $"المدير: {r.ManagerStatus} | HR: {r.HRStatus}");

                    return new RecentDecisionItem(
                        r.RequestId,
                        SanitizeText(r.Employee?.FullName, $"موظف #{r.EmployeeId}"),
                        decision,
                        note,
                        r.CreatedAt.ToString("yyyy-MM-dd HH:mm")
                    );
                })
                .ToList();

            int pendingCount = visibleRequests.Count(r => r.Status == RequestStatus.Pending);
            int approvedCount = visibleRequests.Count(r => r.Status == RequestStatus.Approved);
            int rejectedCount = visibleRequests.Count(r => r.Status == RequestStatus.Rejected);
            int anonymousCount = allUiRequests.Count(r => r.IsAnonymous);

            lock (_syncLock)
            {
                var auditLogs = canViewAuditTrail ? _auditLogs.ToList() : new List<AuditLogEntry>();
                var supportTickets = ReadTickets().Where(t => canViewAuditTrail || t.OwnerId == actorId)
                    .Select(t => t.Item).ToList();

                return new DashboardViewData(
                    CurrentRole: normalizedRole,
                    CurrentEmployeeName: normalizedName,
                    CompanySatisfactionScore: satisfactionScore,
                    IsManagerSatisfied: true,
                    ManagerFeedbackSummary: "البيانات متصلة مباشرة بقاعدة بيانات HR_SmartAnalyticsDB.",
                    CanViewCompanyAnalytics: canViewCompanyAnalytics,
                    CanViewAuditTrail: canViewAuditTrail,
                    VisibleRequests: visibleRequests,
                    AllRequestsForHistory: allRequestsForHistory,
                    RecentDecisions: recentDecisions,
                    PendingCount: pendingCount,
                    ApprovedCount: approvedCount,
                    RejectedCount: rejectedCount,
                    AnonymousCount: anonymousCount,
                    AuditLogs: auditLogs,
                    SupportTickets: supportTickets,
                    DepartmentStabilities: departmentStabilities,
                    HighRiskEmployees: highRiskEmployees
                )
                { Risk = risk?.Summary, Stability = stability, RequestRoute = requestRoute, TicketReadError = _ticketReadError };
            }
        }

        public async Task SubmitRequestAsync(EmployeeRequest model, IFormFile? attachmentFile, bool isAnonymous, string contentRootPath)
        {
            string dbType = MapUiTypeToDbType(model.Type, isAnonymous);
            bool anonFlag = isAnonymous || dbType == "AnonymousReport";

            Employee? employeeEntity = anonFlag ? null : Actor;

            string? attachmentPath = null;
            string? attachmentName = null;

            if (attachmentFile is { Length: > 0 })
            {
                string uploadsFolder = Path.Combine(contentRootPath, "App_Data", "RequestFiles");
                if (!Directory.Exists(uploadsFolder))
                {
                    Directory.CreateDirectory(uploadsFolder);
                }

                string safeFileName = Path.GetFileName(attachmentFile.FileName);
                string uniqueFileName = Guid.NewGuid().ToString("N");
                string filePath = Path.Combine(uploadsFolder, uniqueFileName);

                await using var stream = new FileStream(filePath, FileMode.CreateNew);
                await attachmentFile.CopyToAsync(stream);

                attachmentPath = "private:" + uniqueFileName;
                attachmentName = safeFileName;
            }

            string title = dbType switch
            {
                "SalaryIncrease" => "طلب مراجعة راتب",
                "ExitPermit" => "طلب إذن خروج",
                "Advance" => "طلب سلفة مالية",
                "Complaint" => "ملاحظة إدارية",
                "AnonymousReport" => "بلاغ سري مجهول",
                _ => "طلب إجازة"
            };

            TimeSpan? parsedExitTime = null;
            if (!string.IsNullOrWhiteSpace(model.ExitTime) && TimeSpan.TryParse(model.ExitTime, out var ts))
            {
                parsedExitTime = ts;
            }

            var dbRequest = new DbRequest
            {
                EmployeeId = anonFlag ? null : employeeEntity?.EmployeeId,
                RequestType = dbType,
                Title = title,
                Description = SanitizeText(model.Details, title),
                StartDate = model.StartDate,
                EndDate = model.EndDate,
                ExitTime = parsedExitTime,
                AdvanceAmount = model.AdvanceAmount,
                CurrentSalary = employeeEntity?.CurrentSalary,
                RequestedRaiseAmount = model.RequestedRaiseAmount,
                AttachmentPath = attachmentPath,
                AttachmentName = attachmentName,
                ManagerStatus = "Pending",
                HRStatus = "Pending",
                CreatedAt = DateTime.Now
            };

            _dbContext.EmployeeRequests.Add(dbRequest);
            await _dbContext.SaveChangesAsync();

            lock (_syncLock)
            {
                _auditLogs.Insert(0, new AuditLogEntry
                {
                    Id = GetNextAuditIdLocked(),
                    Action = anonFlag ? "إرسال بلاغ سري مجهول" : "تقديم طلب جديد",
                    PerformedBy = anonFlag ? "مجهول" : SanitizeText(employeeEntity?.FullName, "موظف"),
                    Timestamp = DateTime.Now,
                    Details = $"الطلب #{dbRequest.RequestId} - النوع: {dbType}"
                });
            }
        }

        public bool EditRequest(int id, string? details, DateTime? startDate, DateTime? endDate, string? exitTime, decimal? advanceAmount, decimal? currentSalary, decimal? requestedRaiseAmount)
        {
            if (_role != "Employee") return false;
            var query = Editable(id);
            var existing = query.SingleOrDefault();
            if (existing == null) return false;
            var text = details == null ? existing.Description : SanitizeText(details, existing.Description ?? "");
            var time = existing.ExitTime;
            if (!string.IsNullOrWhiteSpace(exitTime))
            {
                if (!TimeSpan.TryParse(exitTime, out var parsed) || parsed < TimeSpan.Zero ||
                    parsed >= TimeSpan.FromDays(1)) return false;
                time = parsed;
            }
            if (startDate > endDate || advanceAmount < 0 || requestedRaiseAmount < 0) return false;
            int changed = query.ExecuteUpdate(set => set
                .SetProperty(r => r.Description, text)
                .SetProperty(r => r.StartDate, startDate)
                .SetProperty(r => r.EndDate, endDate)
                .SetProperty(r => r.ExitTime, time)
                .SetProperty(r => r.AdvanceAmount, advanceAmount ?? existing.AdvanceAmount)
                .SetProperty(r => r.RequestedRaiseAmount, requestedRaiseAmount ?? existing.RequestedRaiseAmount));
            if (changed == 1) LogDecision(id, "تعديل طلب معلق");
            return changed == 1;
        }

        private IQueryable<DbRequest> Editable(int id)
        {
            var owner = Actor.EmployeeId;
            return _dbContext.EmployeeRequests.AsNoTracking().Where(r =>
                r.RequestId == id && r.EmployeeId == owner && r.RequestType != "AnonymousReport" &&
                r.ManagerStatus == "Pending" && r.HRStatus == "Pending");
        }

        public bool CancelRequest(int id)
        {
            if (_role != "Employee") return false;
            int changed = Editable(id).ExecuteUpdate(set => set
                .SetProperty(r => r.ManagerStatus, "Rejected")
                .SetProperty(r => r.HRStatus, "Rejected")
                .SetProperty(r => r.ManagerNote, "ألغى الموظف الطلب"));
            if (changed == 1) LogDecision(id, "إلغاء طلب من الموظف");
            return changed == 1;
        }

        private void LogDecision(int id, string action)
        {
            lock (_syncLock)
            {
                _auditLogs.Insert(0, new AuditLogEntry
                {
                    Id = GetNextAuditIdLocked(),
                    Action = action,
                    PerformedBy = Actor.FullName,
                    Timestamp = DateTime.Now,
                    Details = $"الطلب #{id} · {_role}"
                });
            }
        }

        private IQueryable<DbRequest> Eligible(int[] ids)
        {
            var actorId = Actor.EmployeeId;
            var requests = _dbContext.EmployeeRequests.AsNoTracking()
                .Where(r => ids.Contains(r.RequestId) && r.EmployeeId != null &&
                    r.EmployeeId != actorId && r.RequestType != "AnonymousReport" &&
                    r.HRStatus == "Pending");
            return _role switch
            {
                "Manager" => requests.Where(r => r.ManagerStatus == "Pending" &&
                    _dbContext.Employees.Any(e => e.EmployeeId == r.EmployeeId &&
                        e.ManagerId == actorId && e.Status == "Active")),
                "HR" => requests.Where(r => r.ManagerStatus == "Approved"),
                _ => requests.Where(r => false)
            };
        }

        public (bool Success, string Message, object? Payload) DecideRequest(int id, bool isApproved, string? managerNote)
            => ApplyDecisions(new[] { id }, isApproved, managerNote, false);

        public (bool Success, string Message, object? Payload) BulkApprove(BulkApproveRequest? payload)
            => ApplyDecisions(payload?.Ids?.Distinct().ToArray() ?? Array.Empty<int>(), true, payload?.Note, true);

        private (bool Success, string Message, object? Payload) ApplyDecisions(
            int[] ids, bool approve, string? note, bool bulk)
        {
            if (_role is not ("HR" or "Manager") || ids.Length is < 1 or > 100 || ids.Any(i => i <= 0))
                return (false, "اختر من طلب واحد إلى 100 طلب ضمن صلاحيتك.", null);
            if ((!approve && string.IsNullOrWhiteSpace(note)) || note?.Length > 500)
                return (false, "سبب الرفض مطلوب، والحد الأقصى 500 حرف.", null);

            bool hr = _role == "HR";
            var next = approve ? "Approved" : "Rejected";
            var label = !approve ? "مرفوض" : hr ? "مقبول نهائياً" : "بانتظار الموارد البشرية";
            var finalNote = SanitizeText(note, label);
            var eligible = Eligible(ids);
            var rows = eligible.Select(r => new {
                r.RequestId,
                r.ManagerNote,
                Name = r.Employee == null ? "" : r.Employee.FullName
            }).ToList();
            const string unavailable = "بعض الطلبات خارج صلاحيتك أو تغيرت حالتها. حدّث الصفحة.";
            if (rows.Count != ids.Length) return (false, unavailable, null);

            if (hr && !bulk && !string.IsNullOrWhiteSpace(note))
            {
                var combined = (rows[0].ManagerNote ?? "") + " | HR: " + finalNote;
                if (combined.Length > 500) return (false, "اختصر الملاحظة لتتسع مع ملاحظة المدير.", null);
            }
            if (hr && bulk && !string.IsNullOrWhiteSpace(note) &&
                rows.Any(x => (x.ManagerNote?.Length ?? 0) + 7 + finalNote.Length > 500))
                return (false, "الملاحظة الجماعية تتجاوز المساحة المتاحة.", null);

            var strategy = _dbContext.Database.CreateExecutionStrategy();
            bool saved = strategy.Execute(() =>
            {
                using var tx = _dbContext.Database.BeginTransaction();

                var raiseTargets = hr && approve
                    ? _dbContext.EmployeeRequests
                        .Include(r => r.Employee)
                        .Where(r => ids.Contains(r.RequestId)
                                    && r.EmployeeId != null
                                    && r.RequestType == "SalaryIncrease"
                                    && r.HRStatus != "Approved"
                                    && r.RequestedRaiseAmount != null
                                    && r.RequestedRaiseAmount > 0)
                        .ToList()
                    : new List<DbRequest>();

                int count;
                if (!hr)
                    count = eligible.ExecuteUpdate(set => set
                        .SetProperty(r => r.ManagerStatus, next)
                        .SetProperty(r => r.ManagerNote, finalNote));
                else if (string.IsNullOrWhiteSpace(note))
                    count = eligible.ExecuteUpdate(set => set.SetProperty(r => r.HRStatus, next));
                else
                    count = eligible.ExecuteUpdate(set => set.SetProperty(r => r.HRStatus, next)
                        .SetProperty(r => r.ManagerNote, r => (r.ManagerNote ?? "") + " | HR: " + finalNote));

                if (count != ids.Length) { tx.Rollback(); return false; }

                foreach (var req in raiseTargets)
                {
                    if (req.Employee == null) continue;
                    var baseSalary = req.CurrentSalary ?? req.Employee.CurrentSalary;
                    req.Employee.CurrentSalary = decimal.Round(baseSalary + req.RequestedRaiseAmount!.Value, 2);
                }
                if (raiseTargets.Count > 0)
                    _dbContext.SaveChanges();

                tx.Commit();
                return true;
            });
            if (!saved) return (false, unavailable, null);
            foreach (var id in ids) LogDecision(id, label);
            var visible = LoadAllUiRequests().Where(r => !r.IsAnonymous).ToList();
            int pendingCount = visible.Count(r => r.Status == RequestStatus.Pending);
            int approvedCount = visible.Count(r => r.Status == RequestStatus.Approved);
            int rejectedCount = visible.Count(r => r.Status == RequestStatus.Rejected);
            var timeText = DateTime.Now.ToString("yyyy-MM-dd HH:mm");
            var updated = rows.Select(x => new {
                id = x.RequestId,
                employeeName = x.Name,
                note = finalNote,
                timeText,
                decisionLabel = label
            }).ToList();
            if (bulk)
                return (true, label, new
                {
                    success = true,
                    count = updated.Count,
                    updated,
                    pendingCount,
                    approvedCount,
                    rejectedCount
                });
            return (true, label, new
            {
                success = true,
                id = ids[0],
                employeeName = rows[0].Name,
                status = next,
                finalStatus = approve && !hr ? "Pending" : next,
                decisionLabel = label,
                note = finalNote,
                timeText,
                pendingCount,
                approvedCount,
                rejectedCount
            });
        }

        public (bool Success, string Message, SupportTicketItem? Ticket) SubmitSupportTicket(string? category, string? priority, string? description, string? queryEmployeeName, string? identityName)
        {
            if (string.IsNullOrWhiteSpace(description))
            {
                return (false, "يرجى كتابة وصف المشكلة.", null);
            }

            lock (_syncLock)
            {
                string ticketNo = "TKT-" + DateTime.UtcNow.ToString("yyyyMMddHHmmssfff", System.Globalization.CultureInfo.InvariantCulture) + "-" + Guid.NewGuid().ToString("N")[..6];
                string cat = string.IsNullOrWhiteSpace(category) ? "عطل فني" : SanitizeText(category, "عطل فني");
                string prio = string.IsNullOrWhiteSpace(priority) ? "متوسطة" : SanitizeText(priority, "متوسطة");
                string timeNow = DateTime.Now.ToString("yyyy-MM-dd HH:mm");

                var item = new SupportTicketItem(ticketNo, cat, prio, SanitizeText(description, string.Empty), "مفتوحة", timeNow);
                if (!SaveTicket(new StoredTicket(Actor.EmployeeId, item), false))
                    return (false, "لم يتم حفظ التذكرة. تحقق من إمكانية الكتابة في مجلد App_Data على الخادم.", null);

                string performedBy = !string.IsNullOrWhiteSpace(queryEmployeeName)
                    ? SanitizeText(queryEmployeeName, "مستخدم النظام")
                    : (!string.IsNullOrWhiteSpace(identityName) ? SanitizeText(identityName, "مستخدم النظام") : "مستخدم النظام");

                _auditLogs.Insert(0, new AuditLogEntry
                {
                    Id = GetNextAuditIdLocked(),
                    Action = "فتح تذكرة دعم فني",
                    PerformedBy = performedBy,
                    Timestamp = DateTime.Now,
                    Details = $"{ticketNo} - {cat} ({prio})"
                });

                return (true, "تم إنشاء التذكرة.", item);
            }
        }

        public (bool Success, string Message, SupportTicketItem? Ticket) DecideSupportTicket(string? ticketNo, bool isApproved, string? reason, string? performedBy)
        {
            if (string.IsNullOrWhiteSpace(ticketNo))
            {
                return (false, "رقم التذكرة غير صالح.", null);
            }

            if (!isApproved && string.IsNullOrWhiteSpace(reason))
            {
                return (false, "يرجى إدخال سبب الرفض قبل رفض التذكرة.", null);
            }

            lock (_syncLock)
            {
                var saved = ReadTickets().FirstOrDefault(t => string.Equals(t.Item.TicketNo, ticketNo.Trim(), StringComparison.OrdinalIgnoreCase));
                if (saved == null)
                {
                    return (false, "التذكرة غير موجودة.", null);
                }

                var existing = saved.Item;
                string finalReason = string.IsNullOrWhiteSpace(reason)
                    ? (isApproved ? "تمت الموافقة وتنفيذ الطلب من مدير النظام." : "تم الرفض.")
                    : SanitizeText(reason, isApproved ? "تمت الموافقة وتنفيذ الطلب من مدير النظام." : "تم الرفض.");

                string newStatus = isApproved ? "مقبولة" : "مرفوضة";
                string decisionTime = DateTime.Now.ToString("yyyy-MM-dd HH:mm");

                var updatedTicket = existing with
                {
                    Status = newStatus,
                    DecisionReason = finalReason,
                    DecisionAtText = decisionTime
                };

                if (!SaveTicket(saved with { Item = updatedTicket }, true))
                    return (false, "تعذّر حفظ قرار التذكرة. تحقق من صلاحيات مجلد App_Data.", null);

                string actor = string.IsNullOrWhiteSpace(performedBy) ? "Admin" : SanitizeText(performedBy, "Admin");
                _auditLogs.Insert(0, new AuditLogEntry
                {
                    Id = GetNextAuditIdLocked(),
                    Action = isApproved ? "قبول تذكرة دعم/صلاحيات" : "رفض تذكرة دعم/صلاحيات",
                    PerformedBy = actor,
                    Timestamp = DateTime.Now,
                    Details = $"{updatedTicket.TicketNo} — الحالة: {newStatus} — السبب: {finalReason}"
                });

                return (true, "تم حفظ قرار التذكرة بنجاح.", updatedTicket);
            }
        }

        public byte[] BuildExecutiveReportBytes()
        {
            if (_role is not ("Admin" or "HR")) throw new UnauthorizedAccessException();
            var risk = RiskSet.Load(_dbContext, null);
            var stability = CalculateHrStability(risk);
            var totalRequests = _dbContext.EmployeeRequests.Count();
            var pendingRequests = _dbContext.EmployeeRequests.Count(r => r.RequestType != "AnonymousReport" &&
                r.ManagerStatus != "Rejected" && r.HRStatus == "Pending");
            var approvedRequests = _dbContext.EmployeeRequests.Count(r => r.ManagerStatus == "Approved" && r.HRStatus == "Approved");
            var anonymousReports = _dbContext.EmployeeRequests.Count(r => r.RequestType == "AnonymousReport");

            var reportContent =
                $"=== التقرير التنفيذي الشهري لاستقرار الكفاءات (SmartHR Enterprise) ===\n" +
                $"تاريخ الإصدار: {DateTime.Now:yyyy-MM-dd HH:mm}\n" +
                $"مؤشر الاستقرار الديناميكي: {stability.Score}% ({stability.Level})\n" +
                $"إجمالي الطلبات المسجلة: {totalRequests}\n" +
                $"الطلبات قيد الانتظار: {pendingRequests}\n" +
                $"الطلبات المعتمدة نهائياً: {approvedRequests}\n" +
                $"البلاغات السرية المسجلة: {anonymousReports}\n" +
                $"الموظفون ذوو الخطورة المرتفعة (AI): {risk.Summary.High}\n";

            return Encoding.UTF8.GetBytes(reportContent);
        }
    }

    [ResponseCache(NoStore = true, Location = ResponseCacheLocation.None)]
    public class DashboardController : Controller
    {
        private readonly IWebHostEnvironment _env;
        private readonly IDashboardService _dashboardService;
        private readonly IAuthService _authService;

        private readonly ITimeLimitedDataProtector _portalProtector;

        public DashboardController(IWebHostEnvironment env, IDashboardService dashboardService,
            IAuthService authService, IDataProtectionProvider dataProtection)
        {
            _env = env;
            _dashboardService = dashboardService;
            _authService = authService;
            _portalProtector = dataProtection.CreateProtector("SmartHR.Dashboard.LoginPortal.v1")
                .ToTimeLimitedDataProtector();
        }

        private bool IsAjaxRequest() => Request.Headers["X-Requested-With"] == "XMLHttpRequest";

        private void ApplyNoCacheHeaders()
        {
            Response.Headers["Cache-Control"] = "no-cache, no-store, must-revalidate";
            Response.Headers["Pragma"] = "no-cache";
            Response.Headers["Expires"] = "0";
        }

        private (bool IsAuthenticated, string Role, string UserName) GetSessionUser()
        {
            return _dashboardService.BindSession(HttpContext.Session);
        }

        private IActionResult PortalConflictView(string targetRole)
        {
            Response.StatusCode = 403;
            ViewData["TargetRole"] = targetRole;
            return View("~/Views/Shared/PortalConflict.cshtml");
        }

        [HttpGet]
        public IActionResult DownloadAttachment(int id)
        {
            ApplyNoCacheHeaders();
            if (!GetSessionUser().IsAuthenticated) return RedirectToAction("Login");
            var (key, name) = _dashboardService.Attachment(id);
            if (string.IsNullOrWhiteSpace(key)) return NotFound();
            string file;
            if (key.StartsWith("private:", StringComparison.Ordinal) &&
                Guid.TryParseExact(key[8..], "N", out var token))
                file = Path.Combine(_env.ContentRootPath, "App_Data", "RequestFiles", token.ToString("N"));
            else if (key.StartsWith("/uploads/", StringComparison.Ordinal) &&
                Path.GetFileName(key) == key[9..] && !key.Contains(".."))
                file = Path.Combine(_env.WebRootPath, "uploads", Path.GetFileName(key));
            else return NotFound();

            if (!System.IO.File.Exists(file)) return NotFound();
            Response.Headers["X-Content-Type-Options"] = "nosniff";
            return PhysicalFile(file, "application/octet-stream", Path.GetFileName(name ?? $"request-{id}"));
        }

        private bool HasRole(params string[] allowedRoles)
        {
            var session = GetSessionUser();
            return session.IsAuthenticated && allowedRoles.Contains(session.Role, StringComparer.OrdinalIgnoreCase);
        }

        public IActionResult PublicHome()
        {
            return View();
        }

        private static string? PortalRole(string? value) => value?.Trim().ToLowerInvariant() switch
        {
            "employee" => "Employee",
            "manager" => "Manager",
            "hr" => "HR",
            "admin" => "Admin",
            _ => null
        };

        private static bool AllowsPortal(string role, string portal) =>
            (portal is "Employee" or "Manager" or "HR" or "Admin") &&
            (role == "Admin" || role == portal);

        private IActionResult PortalPage(string portal, LoginViewModel model, string? error = null)
        {
            ViewBag.PortalName = portal switch
            {
                "Employee" => "بوابة الموظف",
                "Manager" => "بوابة المدير المباشر",
                "HR" => "بوابة الموارد البشرية",
                "Admin" => "بوابة مدير النظام",
                _ => throw new ArgumentOutOfRangeException(nameof(portal))
            };
            ViewBag.PortalRole = portal;
            ViewBag.PortalTicket = _portalProtector.Protect(portal, TimeSpan.FromMinutes(30));
            ViewBag.DemoAccounts = Array.Empty<AuthenticatedUserSession>();
            if (error != null) model.ErrorMessage = error;
            ModelState.Remove(nameof(LoginViewModel.Password));
            model.Password = string.Empty;
            return View("Login", model);
        }

        private IActionResult ChoosePortal()
            => RedirectToAction("PublicHome", "Dashboard", new { }, "portals");

        [HttpGet]
        public IActionResult Login([FromQuery] string? role = null)
        {
            ApplyNoCacheHeaders();
            var session = GetSessionUser();
            if (Request.Query["role"].Count > 1)
                return BadRequest("اختر بوابة واحدة فقط.");

            if (string.IsNullOrWhiteSpace(role))
            {
                if (session.IsAuthenticated) return RedirectToAction("Index");
                return ChoosePortal();
            }

            string? portal = PortalRole(role);
            if (portal == null) return BadRequest("البوابة غير معروفة.");

            if (session.IsAuthenticated)
            {
                if (AllowsPortal(session.Role, portal)) return RedirectToAction("Index");
                return PortalConflictView(portal);
            }
            return PortalPage(portal, new LoginViewModel());
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult Login(LoginViewModel model, [FromForm] string? portalTicket)
        {
            ApplyNoCacheHeaders();
            if (!Request.HasFormContentType || Request.Form["portalTicket"].Count != 1 ||
                string.IsNullOrWhiteSpace(portalTicket) || portalTicket.Length > 2048)
                return BadRequest("تعذّر تحديد البوابة. اختر بوابتك مجدداً من الصفحة الرئيسية.");

            string? portal;
            try
            {
                portal = PortalRole(_portalProtector.Unprotect(portalTicket));
            }
            catch (System.Security.Cryptography.CryptographicException)
            {
                return BadRequest("انتهت صلاحية نموذج الدخول أو تغيّر. افتح البوابة مجدداً.");
            }
            catch (FormatException)
            {
                return BadRequest("نموذج الدخول غير صالح. افتح البوابة مجدداً.");
            }

            if (portal == null) return BadRequest("البوابة غير معروفة.");
            if (Request.Query.ContainsKey("role") &&
                (Request.Query["role"].Count != 1 || PortalRole(Request.Query["role"].ToString()) != portal))
                return BadRequest("البوابة لا تطابق نموذج الدخول.");

            var previous = GetSessionUser();
            if (previous.IsAuthenticated)
            {
                if (AllowsPortal(previous.Role, portal)) return RedirectToAction("Index");
                return PortalConflictView(portal);
            }

            if (!ModelState.IsValid || string.IsNullOrWhiteSpace(model.Identifier) ||
                string.IsNullOrWhiteSpace(model.Password))
                return PortalPage(portal, model, "تحقق من المعرّف وكلمة المرور.");

            var user = _authService.Authenticate(model.Identifier, model.Password);
            if (user == null)
                return PortalPage(portal, model, "بيانات الدخول غير صحيحة أو الحساب غير نشط.");

            if (!AllowsPortal(user.Role, portal))
                return PortalPage(portal, model, "هذا الحساب غير مخوّل للدخول من هذه البوابة. اختر البوابة المخصّصة لحسابك.");

            var session = HttpContext.Session;
            session.Clear();
            session.SetString("SmartHR_Role", user.Role);
            session.SetString("SmartHR_UserName", user.DisplayName);
            session.SetString("SmartHR_Identifier", user.Identifier);

            var verified = _dashboardService.BindSession(session, model.Identifier);
            if (!verified.IsAuthenticated || verified.Role != user.Role || !AllowsPortal(verified.Role, portal))
            {
                session.Clear();
                return PortalPage(portal, model, "الحساب غير نشط أو تغيّرت صلاحياته.");
            }

            return RedirectToAction("Index");
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult Logout(string? targetRole = null)
        {
            ApplyNoCacheHeaders();
            HttpContext.Session.Clear();
            var portal = PortalRole(targetRole);
            return portal != null
                ? RedirectToAction(nameof(Login), new { role = portal })
                : RedirectToAction("PublicHome", "Dashboard");
        }

        [HttpGet]
        public IActionResult StabilityMetrics()
        {
            if (!HasRole("HR", "Admin")) return StatusCode(403);
            return Json(_dashboardService.CalculateHrStability());
        }

        public IActionResult Index()
        {
            ApplyNoCacheHeaders();

            var session = GetSessionUser();
            if (!session.IsAuthenticated)
            {
                return RedirectToAction("Login");
            }

            var data = _dashboardService.GetDashboardData(session.Role, session.UserName);

            ViewBag.CurrentRole = data.CurrentRole;
            ViewBag.CurrentEmployeeName = data.CurrentEmployeeName;
            ViewBag.CompanySatisfactionScore = data.CompanySatisfactionScore;
            ViewBag.IsManagerSatisfied = data.IsManagerSatisfied;
            ViewBag.ManagerFeedbackSummary = data.ManagerFeedbackSummary;
            ViewBag.CanViewCompanyAnalytics = data.CanViewCompanyAnalytics;
            ViewBag.CanViewAuditTrail = data.CanViewAuditTrail;
            ViewBag.AllRequestsForHistory = data.AllRequestsForHistory;
            ViewBag.RecentDecisions = data.RecentDecisions;
            ViewBag.PendingCount = data.PendingCount;
            ViewBag.ApprovedCount = data.ApprovedCount;
            ViewBag.RejectedCount = data.RejectedCount;
            ViewBag.AnonymousCount = data.AnonymousCount;
            ViewBag.AuditLogs = data.AuditLogs;
            ViewBag.SupportTickets = data.SupportTickets;
            ViewBag.TicketReadError = data.TicketReadError;
            ViewBag.DepartmentStabilities = data.DepartmentStabilities;
            ViewBag.HighRiskEmployees = data.HighRiskEmployees;
            ViewBag.DepartureRisk = data.Risk;
            ViewBag.HrStability = data.Stability;
            ViewBag.RequestRoute = data.RequestRoute;

            return View(data.VisibleRequests);
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public async Task<IActionResult> SubmitRequest(EmployeeRequest model, IFormFile? attachmentFile, bool isAnonymous = false)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return RedirectToAction("Login");

            if (!HasRole("Employee", "Manager", "HR"))
                return StatusCode(403);

            if (!isAnonymous)
            {
                model.EmployeeName = session.UserName;
            }

            if (attachmentFile is { Length: > 10485760 } ||
                (attachmentFile != null && Path.GetFileName(attachmentFile.FileName).Length > 200))
                return BadRequest("المرفق يتجاوز 10 ميغابايت أو اسم الملف طويل.");
            await _dashboardService.SubmitRequestAsync(model, attachmentFile, isAnonymous, _env.ContentRootPath);
            return RedirectToAction("Index");
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult EditRequest(int id, string? details, DateTime? startDate, DateTime? endDate, string? exitTime, decimal? advanceAmount, decimal? currentSalary, decimal? requestedRaiseAmount)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return RedirectToAction("Login");

            if (!HasRole("Employee"))
                return StatusCode(403);

            if (!ModelState.IsValid || !_dashboardService.EditRequest(id, details, startDate, endDate, exitTime,
                advanceAmount, currentSalary, requestedRaiseAmount))
                return Conflict("الطلب غير متاح للتعديل أو البيانات غير صالحة.");
            return RedirectToAction("Index");
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult CancelRequest(int id)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return RedirectToAction("Login");

            if (!HasRole("Employee"))
                return StatusCode(403);

            if (!_dashboardService.CancelRequest(id)) return Conflict("الطلب غير متاح للإلغاء.");
            return RedirectToAction("Index");
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult DecideRequest(int id, bool isApproved, string? managerNote)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
            {
                return IsAjaxRequest()
                    ? Json(new { success = false, message = "انتهت الجلسة، يرجى تسجيل الدخول." })
                    : RedirectToAction("Login");
            }

            if (!HasRole("Manager", "HR"))
            {
                return IsAjaxRequest()
                    ? Json(new { success = false, message = "غير مصرح لك باتخاذ قرار على الطلبات." })
                    : Forbid();
            }

            if (!ModelState.IsValid || !ModelState.ContainsKey("isApproved"))
                return BadRequest(new { success = false, message = "حدّد القرار." });
            var result = _dashboardService.DecideRequest(id, isApproved, managerNote);

            if (!result.Success)
            {
                return IsAjaxRequest()
                    ? Json(new { success = false, message = result.Message })
                    : RedirectToAction("Index");
            }

            return IsAjaxRequest()
                ? Json(result.Payload)
                : RedirectToAction("Index");
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult BulkApprove([FromBody] BulkApproveRequest? payload)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return Json(new { success = false, message = "انتهت الجلسة، يرجى تسجيل الدخول." });

            if (!HasRole("Manager", "HR"))
                return Json(new { success = false, message = "غير مصرح لك بالموافقة الجماعية." });

            if (!ModelState.IsValid) return BadRequest(new { success = false, message = "بيانات غير صالحة." });
            var result = _dashboardService.BulkApprove(payload);

            if (!result.Success)
                return Json(new { success = false, message = result.Message });

            return Json(result.Payload);
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult SubmitSupportTicket(string? category, string? priority, string? description)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return Json(new { success = false, message = "انتهت الجلسة، يرجى تسجيل الدخول." });

            var result = _dashboardService.SubmitSupportTicket(
                category,
                priority,
                description,
                session.UserName,
                User.Identity?.Name
            );

            if (!result.Success)
                return Json(new { success = false, message = result.Message });

            return Json(new { success = true, ticket = result.Ticket });
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult DecideSupportTicket(string? ticketNo, bool isApproved, string? reason)
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return Json(new { success = false, message = "انتهت الجلسة، يرجى تسجيل الدخول." });

            if (!HasRole("Admin"))
                return Json(new { success = false, message = "هذه العملية مخصصة لمدير النظام فقط." });

            var result = _dashboardService.DecideSupportTicket(ticketNo, isApproved, reason, session.UserName);
            if (!result.Success)
                return Json(new { success = false, message = result.Message });

            return Json(new { success = true, ticket = result.Ticket });
        }

        [HttpGet]
        public IActionResult ExportExecutiveReport()
        {
            var session = GetSessionUser();
            if (!session.IsAuthenticated)
                return RedirectToAction("Login");

            if (!HasRole("HR", "Admin"))
                return StatusCode(403);

            var fileBytes = _dashboardService.BuildExecutiveReportBytes();
            return File(fileBytes, "text/plain; charset=utf-8", $"Executive_HR_Report_{DateTime.Now:yyyyMMdd}.txt");
        }
    }
}