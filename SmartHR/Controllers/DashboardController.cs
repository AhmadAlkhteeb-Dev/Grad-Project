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
    );

    public interface IDashboardService
    {
        DashboardViewData GetDashboardData(string role, string employeeName);
        Task SubmitRequestAsync(EmployeeRequest model, IFormFile? attachmentFile, bool isAnonymous, string webRootPath);
        void EditRequest(int id, string? details, DateTime? startDate, DateTime? endDate, string? exitTime, decimal? advanceAmount, decimal? currentSalary, decimal? requestedRaiseAmount);
        void CancelRequest(int id);
        (bool Success, string Message, object? Payload) DecideRequest(int id, bool isApproved, string? managerNote);
        (bool Success, string Message, object? Payload) BulkApprove(BulkApproveRequest? payload);
        (bool Success, string Message, SupportTicketItem? Ticket) SubmitSupportTicket(string? category, string? priority, string? description, string? queryEmployeeName, string? identityName);
        (bool Success, string Message, SupportTicketItem? Ticket) DecideSupportTicket(string? ticketNo, bool isApproved, string? reason, string? performedBy);
        byte[] BuildExecutiveReportBytes();
    }

    public class DashboardService : IDashboardService
    {
        private readonly AppDbContext _dbContext;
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

        private static readonly List<SupportTicketItem> _supportTickets =
        [
            new SupportTicketItem("TKT-2041", "عطل فني", "متوسط", "تأخر ظهور إشعار تعديل تاريخ الإجازة بعد الحفظ.", "قيد المعالجة", "منذ ساعتين"),
            new SupportTicketItem("TKT-2038", "صلاحيات", "عالية", "التحقق من عزل البلاغات السرية عن المدير المباشر.", "مفتوحة", "أمس")
        ];

        public DashboardService(AppDbContext dbContext)
        {
            _dbContext = dbContext;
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

            // رموز ترميز تالفة معروفة أو علامات استبدال
            if (text.Contains("مŠ") || text.Contains("م\u0640") || text.Contains('\uFFFD') || text.Contains("؟") && text.Contains("م"))
                return true;

            // مقاطع غير مألوفة ناتجة عن خلل ترميز العربية
            string[] badFragments = ["نؤم", "ءنŠم", "ءن", "ؤم", "Š", "050050", "0050"];
            if (badFragments.Any(f => text.Contains(f, StringComparison.OrdinalIgnoreCase)))
                return true;

            // تكرار مفرط لحرف الميم أو "050" أو النقاط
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

            // إذا كان النص يحتوي على حروف عربية ولكنه يتضمن رموزاً غير عربية شاذة متناثرة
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

        private static double NormalizeRiskPercent(double rawValue)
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
            var dbItems = _dbContext.EmployeeRequests
                .AsNoTracking()
                .Include(r => r.Employee)
                    .ThenInclude(e => e!.Department)
                .OrderByDescending(r => r.CreatedAt)
                .ThenByDescending(r => r.RequestId)
                .ToList();

            return dbItems.Select(MapToUiRequest).ToList();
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
            var employees = _dbContext.Employees
                .AsNoTracking()
                .Include(e => e.Department)
                .ToList();

            var empLookup = employees.ToDictionary(e => e.EmployeeId, e => e);

            return latestPredictions
                .Where(p =>
                {
                    double pct = NormalizeRiskPercent((double)p.RiskProbability);
                    bool highByLabel = !string.IsNullOrWhiteSpace(p.RiskLevel) &&
                        (p.RiskLevel.Equals("High", StringComparison.OrdinalIgnoreCase) ||
                         p.RiskLevel.Contains("مرتفع") ||
                         p.RiskLevel.Contains("عالي"));

                    return highByLabel || pct >= 70.0;
                })
                .OrderByDescending(p => NormalizeRiskPercent((double)p.RiskProbability))
                .ThenBy(p => p.EmployeeId)
                .Select(p =>
                {
                    empLookup.TryGetValue(p.EmployeeId, out var emp);
                    string empName = SanitizeText(emp?.FullName, $"موظف #{p.EmployeeId}");
                    string deptName = SanitizeText(emp?.Department?.DepartmentName, "غير محدد");
                    double pct = Math.Round(NormalizeRiskPercent((double)p.RiskProbability), 1);
                    string levelText = SanitizeText(p.RiskLevel, "High");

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

        public DashboardViewData GetDashboardData(string role, string employeeName)
        {
            var validRoles = new[] { "Employee", "Manager", "HR", "Admin" };
            var normalizedRole = validRoles.Contains(role) ? role : "Employee";
            var normalizedName = SanitizeText(employeeName, "موظف");

            bool canViewCompanyAnalytics = normalizedRole is "Manager" or "HR";
            bool canViewAuditTrail = normalizedRole == "Admin";

            var allUiRequests = LoadAllUiRequests();

            var latestPredictions = _dbContext.AttritionPredictions
                .AsNoTracking()
                .Where(p => p.IsLatest)
                .ToList();

            int satisfactionScore = 88;
            if (latestPredictions.Count > 0)
            {
                var avgRiskPct = latestPredictions.Average(p => NormalizeRiskPercent((double)p.RiskProbability));
                satisfactionScore = Math.Clamp((int)Math.Round(100.0 - avgRiskPct), 10, 99);
            }

            var departmentStabilities = BuildDepartmentStabilities(latestPredictions);
            var highRiskEmployees = BuildHighRiskEmployees(latestPredictions);

            List<EmployeeRequest> visibleRequests = normalizedRole switch
            {
                "Employee" => allUiRequests
                    .Where(r => !r.IsAnonymous && string.Equals(r.EmployeeName, normalizedName, StringComparison.OrdinalIgnoreCase))
                    .ToList(),
                "Manager" => allUiRequests
                    .Where(r => !r.IsAnonymous)
                    .ToList(),
                "HR" => allUiRequests.ToList(),
                _ => new List<EmployeeRequest>()
            };

            var allRequestsForHistory = allUiRequests.Where(r => !r.IsAnonymous).ToList();

            var recentDecisions = _dbContext.EmployeeRequests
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
                var supportTickets = _supportTickets.ToList();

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
                );
            }
        }

        public async Task SubmitRequestAsync(EmployeeRequest model, IFormFile? attachmentFile, bool isAnonymous, string webRootPath)
        {
            string dbType = MapUiTypeToDbType(model.Type, isAnonymous);
            bool anonFlag = isAnonymous || dbType == "AnonymousReport";

            Employee? employeeEntity = null;
            if (!anonFlag)
            {
                string targetEmployee = string.IsNullOrWhiteSpace(model.EmployeeName)
                    ? "عمر الخطيب"
                    : SanitizeText(model.EmployeeName, "عمر الخطيب");

                employeeEntity = await _dbContext.Employees
                    .FirstOrDefaultAsync(e => e.FullName == targetEmployee || e.EmployeeCode == targetEmployee)
                    ?? await _dbContext.Employees.OrderBy(e => e.EmployeeId).FirstAsync();
            }

            string? attachmentPath = null;
            string? attachmentName = null;

            if (attachmentFile is { Length: > 0 })
            {
                string uploadsFolder = Path.Combine(webRootPath, "uploads");
                if (!Directory.Exists(uploadsFolder))
                {
                    Directory.CreateDirectory(uploadsFolder);
                }

                string safeFileName = Path.GetFileName(attachmentFile.FileName);
                string uniqueFileName = $"{Guid.NewGuid()}_{safeFileName}";
                string filePath = Path.Combine(uploadsFolder, uniqueFileName);

                await using var stream = new FileStream(filePath, FileMode.Create);
                await attachmentFile.CopyToAsync(stream);

                attachmentPath = "/uploads/" + uniqueFileName;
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
                CurrentSalary = model.CurrentSalary ?? employeeEntity?.CurrentSalary,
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

        public void EditRequest(int id, string? details, DateTime? startDate, DateTime? endDate, string? exitTime, decimal? advanceAmount, decimal? currentSalary, decimal? requestedRaiseAmount)
        {
            var dbReq = _dbContext.EmployeeRequests.FirstOrDefault(r => r.RequestId == id);
            if (dbReq != null && dbReq.ManagerStatus == "Pending" && dbReq.HRStatus == "Pending")
            {
                if (details != null) dbReq.Description = SanitizeText(details, dbReq.Description ?? string.Empty);
                dbReq.StartDate = startDate;
                dbReq.EndDate = endDate;
                if (!string.IsNullOrWhiteSpace(exitTime) && TimeSpan.TryParse(exitTime, out var ts))
                    dbReq.ExitTime = ts;
                if (advanceAmount.HasValue) dbReq.AdvanceAmount = advanceAmount;
                if (currentSalary.HasValue) dbReq.CurrentSalary = currentSalary;
                if (requestedRaiseAmount.HasValue) dbReq.RequestedRaiseAmount = requestedRaiseAmount;

                _dbContext.SaveChanges();

                lock (_syncLock)
                {
                    _auditLogs.Insert(0, new AuditLogEntry
                    {
                        Id = GetNextAuditIdLocked(),
                        Action = "تعديل طلب معلق",
                        PerformedBy = "مستخدم النظام",
                        Timestamp = DateTime.Now,
                        Details = $"تعديل بيانات الطلب #{id}"
                    });
                }
            }
        }

        public void CancelRequest(int id)
        {
            var dbReq = _dbContext.EmployeeRequests.FirstOrDefault(r => r.RequestId == id);
            if (dbReq != null && dbReq.ManagerStatus == "Pending" && dbReq.HRStatus == "Pending")
            {
                dbReq.ManagerStatus = "Rejected";
                dbReq.HRStatus = "Rejected";
                _dbContext.SaveChanges();

                lock (_syncLock)
                {
                    _auditLogs.Insert(0, new AuditLogEntry
                    {
                        Id = GetNextAuditIdLocked(),
                        Action = "إلغاء طلب من الموظف",
                        PerformedBy = "مستخدم النظام",
                        Timestamp = DateTime.Now,
                        Details = $"إلغاء الطلب #{id}"
                    });
                }
            }
        }

        public (bool Success, string Message, object? Payload) DecideRequest(int id, bool isApproved, string? managerNote)
        {
            var dbReq = _dbContext.EmployeeRequests
                .Include(r => r.Employee)
                .FirstOrDefault(r => r.RequestId == id && r.RequestType != "AnonymousReport");

            if (dbReq == null)
            {
                return (false, "الطلب غير موجود.", null);
            }

            if (!isApproved && string.IsNullOrWhiteSpace(managerNote))
            {
                return (false, "ملاحظة القرار إجبارية عند رفض الطلب.", null);
            }

            string finalNote = string.IsNullOrWhiteSpace(managerNote)
                ? "تمت الموافقة على الطلب."
                : SanitizeText(managerNote, "تمت الموافقة على الطلب.");

            dbReq.ManagerStatus = isApproved ? "Approved" : "Rejected";
            dbReq.ManagerNote = finalNote;
            if (!isApproved)
            {
                dbReq.HRStatus = "Rejected";
            }

            _dbContext.SaveChanges();

            string decisionLabel = isApproved ? "مقبول" : "مرفوض";
            string timeNow = DateTime.Now.ToString("yyyy-MM-dd HH:mm");
            string empName = SanitizeText(dbReq.Employee?.FullName, "موظف");

            lock (_syncLock)
            {
                _auditLogs.Insert(0, new AuditLogEntry
                {
                    Id = GetNextAuditIdLocked(),
                    Action = isApproved ? "قبول طلب إداري" : "رفض طلب إداري",
                    PerformedBy = "المدير المباشر",
                    Timestamp = DateTime.Now,
                    Details = $"معرف الطلب #{id} - الحالة: {dbReq.ManagerStatus} ({finalNote})"
                });
            }

            var managerVisible = LoadAllUiRequests().Where(r => !r.IsAnonymous).ToList();
            var payload = new
            {
                success = true,
                id = dbReq.RequestId,
                employeeName = empName,
                status = isApproved ? RequestStatus.Approved.ToString() : RequestStatus.Rejected.ToString(),
                decisionLabel,
                note = finalNote,
                timeText = timeNow,
                pendingCount = managerVisible.Count(r => r.Status == RequestStatus.Pending),
                approvedCount = managerVisible.Count(r => r.Status == RequestStatus.Approved),
                rejectedCount = managerVisible.Count(r => r.Status == RequestStatus.Rejected)
            };

            return (true, "تم تحديث حالة الطلب.", payload);
        }

        public (bool Success, string Message, object? Payload) BulkApprove(BulkApproveRequest? payload)
        {
            if (payload?.Ids == null || !payload.Ids.Any())
            {
                return (false, "يرجى تحديد طلب واحد على الأقل.", null);
            }

            string note = string.IsNullOrWhiteSpace(payload.Note)
                ? "تمت الموافقة الجماعية من المدير المباشر."
                : SanitizeText(payload.Note, "تمت الموافقة الجماعية من المدير المباشر.");

            string timeNow = DateTime.Now.ToString("yyyy-MM-dd HH:mm");
            var updated = new List<object>();

            var targetRequests = _dbContext.EmployeeRequests
                .Include(r => r.Employee)
                .Where(r => payload.Ids.Contains(r.RequestId) && r.RequestType != "AnonymousReport" && r.ManagerStatus == "Pending")
                .ToList();

            foreach (var req in targetRequests)
            {
                req.ManagerStatus = "Approved";
                req.ManagerNote = note;
                updated.Add(new { id = req.RequestId, employeeName = SanitizeText(req.Employee?.FullName, "موظف"), note, timeText = timeNow });

                lock (_syncLock)
                {
                    _auditLogs.Insert(0, new AuditLogEntry
                    {
                        Id = GetNextAuditIdLocked(),
                        Action = "موافقة جماعية",
                        PerformedBy = "المدير المباشر",
                        Timestamp = DateTime.Now,
                        Details = $"ضمن دفعة - اعتماد الطلب #{req.RequestId}"
                    });
                }
            }

            _dbContext.SaveChanges();

            var managerVisible = LoadAllUiRequests().Where(r => !r.IsAnonymous).ToList();
            var responsePayload = new
            {
                success = true,
                count = updated.Count,
                updated,
                pendingCount = managerVisible.Count(r => r.Status == RequestStatus.Pending),
                approvedCount = managerVisible.Count(r => r.Status == RequestStatus.Approved),
                rejectedCount = managerVisible.Count(r => r.Status == RequestStatus.Rejected)
            };

            return (true, "تمت الموافقة الجماعية.", responsePayload);
        }

        public (bool Success, string Message, SupportTicketItem? Ticket) SubmitSupportTicket(string? category, string? priority, string? description, string? queryEmployeeName, string? identityName)
        {
            if (string.IsNullOrWhiteSpace(description))
            {
                return (false, "يرجى كتابة وصف المشكلة.", null);
            }

            lock (_syncLock)
            {
                string ticketNo = "TKT-" + (2042 + _supportTickets.Count);
                string cat = string.IsNullOrWhiteSpace(category) ? "عطل فني" : SanitizeText(category, "عطل فني");
                string prio = string.IsNullOrWhiteSpace(priority) ? "متوسطة" : SanitizeText(priority, "متوسطة");
                string timeNow = DateTime.Now.ToString("yyyy-MM-dd HH:mm");

                var item = new SupportTicketItem(ticketNo, cat, prio, SanitizeText(description, string.Empty), "مفتوحة", timeNow);
                _supportTickets.Insert(0, item);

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
                int idx = _supportTickets.FindIndex(t => string.Equals(t.TicketNo, ticketNo.Trim(), StringComparison.OrdinalIgnoreCase));
                if (idx < 0)
                {
                    return (false, "التذكرة غير موجودة.", null);
                }

                var existing = _supportTickets[idx];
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

                _supportTickets[idx] = updatedTicket;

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
            var totalRequests = _dbContext.EmployeeRequests.Count();
            var pendingRequests = _dbContext.EmployeeRequests.Count(r => r.ManagerStatus == "Pending" || r.HRStatus == "Pending");
            var approvedRequests = _dbContext.EmployeeRequests.Count(r => r.ManagerStatus == "Approved" && r.HRStatus == "Approved");
            var anonymousReports = _dbContext.EmployeeRequests.Count(r => r.RequestType == "AnonymousReport");
            var highRiskCount = _dbContext.AttritionPredictions.Count(p => p.IsLatest && p.RiskLevel.ToLower() == "high");

            var reportContent =
                $"=== التقرير التنفيذي الشهري لاستقرار الكفاءات (SmartHR Enterprise) ===\n" +
                $"تاريخ الإصدار: {DateTime.Now:yyyy-MM-dd HH:mm}\n" +
                $"إجمالي الطلبات المسجلة: {totalRequests}\n" +
                $"الطلبات قيد الانتظار: {pendingRequests}\n" +
                $"الطلبات المعتمدة نهائياً: {approvedRequests}\n" +
                $"البلاغات السرية المسجلة: {anonymousReports}\n" +
                $"الموظفون ذوو الخطورة المرتفعة (AI): {highRiskCount}\n";

            return Encoding.UTF8.GetBytes(reportContent);
        }
    }

    public class DashboardController : Controller
    {
        private readonly IWebHostEnvironment _env;
        private readonly IDashboardService _dashboardService;
        private readonly IAuthService _authService;

        public DashboardController(IWebHostEnvironment env, IDashboardService dashboardService, IAuthService authService)
        {
            _env = env;
            _dashboardService = dashboardService;
            _authService = authService;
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
            var role = HttpContext.Session.GetString("SmartHR_Role");
            var userName = HttpContext.Session.GetString("SmartHR_UserName");

            if (string.IsNullOrWhiteSpace(role) || string.IsNullOrWhiteSpace(userName))
                return (false, string.Empty, string.Empty);

            return (true, role, userName);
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

        [HttpGet]
        public IActionResult Login()
        {
            ApplyNoCacheHeaders();

            var session = GetSessionUser();
            if (session.IsAuthenticated)
            {
                return RedirectToAction("Index");
            }

            ViewBag.DemoAccounts = _authService.GetDemoAccounts();
            return View(new LoginViewModel());
        }

        [HttpPost]
        [ValidateAntiForgeryToken]
        public IActionResult Login(LoginViewModel model)
        {
            ApplyNoCacheHeaders();

            if (!ModelState.IsValid)
            {
                ViewBag.DemoAccounts = _authService.GetDemoAccounts();
                return View(model);
            }

            var user = _authService.Authenticate(model.Identifier, model.Password);
            if (user == null)
            {
                model.ErrorMessage = "بيانات الدخول غير صحيحة، يرجى التحقق من المعرّف وكلمة المرور.";
                ViewBag.DemoAccounts = _authService.GetDemoAccounts();
                return View(model);
            }

            HttpContext.Session.Clear();
            HttpContext.Session.SetString("SmartHR_Role", user.Role);
            HttpContext.Session.SetString("SmartHR_UserName", user.DisplayName);
            HttpContext.Session.SetString("SmartHR_Identifier", user.Identifier);

            return RedirectToAction("Index");
        }

        public IActionResult Logout()
        {
            ApplyNoCacheHeaders();
            HttpContext.Session.Remove("SmartHR_Role");
            HttpContext.Session.Remove("SmartHR_UserName");
            HttpContext.Session.Remove("SmartHR_Identifier");
            HttpContext.Session.Clear();
            return RedirectToAction("Login");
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
            ViewBag.DepartmentStabilities = data.DepartmentStabilities;
            ViewBag.HighRiskEmployees = data.HighRiskEmployees;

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
                return Forbid();

            if (!isAnonymous)
            {
                model.EmployeeName = session.UserName;
            }

            await _dashboardService.SubmitRequestAsync(model, attachmentFile, isAnonymous, _env.WebRootPath);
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
                return Forbid();

            _dashboardService.EditRequest(id, details, startDate, endDate, exitTime, advanceAmount, currentSalary, requestedRaiseAmount);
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
                return Forbid();

            _dashboardService.CancelRequest(id);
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

            if (!HasRole("Manager", "HR", "Admin"))
                return Forbid();

            var fileBytes = _dashboardService.BuildExecutiveReportBytes();
            return File(fileBytes, "text/plain; charset=utf-8", $"Executive_HR_Report_{DateTime.Now:yyyyMMdd}.txt");
        }
    }
}