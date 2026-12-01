using Microsoft.AspNetCore.Identity;
using Microsoft.EntityFrameworkCore;
using SmartHR.Data;
using SmartHR.Models;
using SmartHR_Platform.Models;
using System;
using System.Collections.Generic;
using System.Linq;
using DbEmployee = SmartHR.Models.Employee;

namespace SmartHR_Platform.Controllers
{
    public interface IAuthService
    {
        AuthenticatedUserSession? Authenticate(string identifier, string password);
        IReadOnlyList<AuthenticatedUserSession> GetDemoAccounts();
    }

    public class AuthService : IAuthService
    {
        private readonly AppDbContext _dbContext;
        private readonly PasswordHasher<DbEmployee> _passwordHasher = new();

        // الحسابات الأربعة الأساسية حسب الأدوار
        private static readonly List<AuthenticatedUserSession> _demoUsers = new()
        {
            new AuthenticatedUserSession
            {
                Identifier = "EMP-001",
                DisplayName = "أحمد ",
                Role = "Admin",
                Department = "IT & Security"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-002",
                DisplayName = "سارة ",
                Role = "HR",
                Department = "Human Resources"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-003",
                DisplayName = "خالد ",
                Role = "Manager",
                Department = "Sales"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-004",
                DisplayName = "عمر ",
                Role = "Employee",
                Department = "Sales"
            }
        };

        // كلمات مرور افتراضية للحسابات الأربعة عند استخدام الوضع التجريبي
        private static readonly Dictionary<string, string> _demoPasswords = new(StringComparer.OrdinalIgnoreCase)
        {
            { "EMP-001", "123456" },
            { "EMP-002", "123456" },
            { "EMP-003", "123456" },
            { "EMP-004", "123456" }
        };

        public AuthService(AppDbContext dbContext)
        {
            _dbContext = dbContext;
        }

        private string NormalizeRole(string? role)
        {
            if (string.IsNullOrWhiteSpace(role))
                return "Employee";

            return role.Trim().ToLowerInvariant() switch
            {
                "admin" or "administrator" or "مدير النظام" => "Admin",
                "hr" or "human resources" or "موارد بشرية" => "HR",
                "manager" or "مدير" or "مدير مباشر" => "Manager",
                _ => "Employee"
            };
        }

        private bool IsValidPassword(DbEmployee employee, string providedPassword)
        {
            if (string.IsNullOrWhiteSpace(employee.PasswordHash))
                return false;

            // إذا كان الهاش في الداتا بيس قيمة تجريبية نصية مؤقتة مثل HASH_123456
            if (employee.PasswordHash.StartsWith("HASH_", StringComparison.OrdinalIgnoreCase))
            {
                var expectedDevPass = employee.PasswordHash["HASH_".Length..];
                return providedPassword == expectedDevPass || providedPassword == employee.PasswordHash;
            }

            // التحقق القياسي عبر PasswordHasher<Employee>
            var result = _passwordHasher.VerifyHashedPassword(employee, employee.PasswordHash, providedPassword);
            return result is PasswordVerificationResult.Success or PasswordVerificationResult.SuccessRehashNeeded;
        }

        public AuthenticatedUserSession? Authenticate(string identifier, string password)
        {
            if (string.IsNullOrWhiteSpace(identifier) || string.IsNullOrWhiteSpace(password))
                return null;

            var normalizedId = identifier.Trim();

            // 1. البحث والتحقق من جدول Employees في قاعدة البيانات HR_SmartAnalyticsDB
            var dbEmployee = _dbContext.Employees
                .AsNoTracking()
                .Include(e => e.Department)
                .FirstOrDefault(e =>
                    e.Status == "Active" &&
                    (e.EmployeeCode.ToLower() == normalizedId.ToLower() ||
                     e.Email.ToLower() == normalizedId.ToLower() ||
                     e.FullName.ToLower() == normalizedId.ToLower()));

            if (dbEmployee != null)
            {
                if (!IsValidPassword(dbEmployee, password))
                    return null;

                return new AuthenticatedUserSession
                {
                    Identifier = dbEmployee.EmployeeCode,
                    DisplayName = dbEmployee.FullName,
                    Role = NormalizeRole(dbEmployee.Role),
                    Department = dbEmployee.Department?.DepartmentName ?? "General"
                };
            }

            // 2. التحقق من الحسابات التجريبية الأربعة إذا لم يكن المستخدم موجوداً في الداتا بيس
            var demoUser = _demoUsers.FirstOrDefault(u =>
                u.Identifier.Equals(normalizedId, StringComparison.OrdinalIgnoreCase) ||
                u.DisplayName.Equals(normalizedId, StringComparison.OrdinalIgnoreCase));

            if (demoUser != null &&
                _demoPasswords.TryGetValue(demoUser.Identifier, out var expectedPass) &&
                password == expectedPass)
            {
                return new AuthenticatedUserSession
                {
                    Identifier = demoUser.Identifier,
                    DisplayName = demoUser.DisplayName,
                    Role = NormalizeRole(demoUser.Role),
                    Department = demoUser.Department
                };
            }

            return null;
        }

        public IReadOnlyList<AuthenticatedUserSession> GetDemoAccounts()
        {
            var dbAccounts = _dbContext.Employees
                .AsNoTracking()
                .Include(e => e.Department)
                .Where(e => e.Status == "Active")
                .OrderBy(e => e.EmployeeId)
                .Select(e => new AuthenticatedUserSession
                {
                    Identifier = e.EmployeeCode,
                    DisplayName = e.FullName,
                    Role = e.Role,
                    Department = e.Department != null ? e.Department.DepartmentName : "General"
                })
                .ToList();

            var sourceAccounts = dbAccounts.Count > 0 ? dbAccounts : _demoUsers;

            return sourceAccounts
                .Select(a => new AuthenticatedUserSession
                {
                    Identifier = a.Identifier,
                    DisplayName = a.DisplayName,
                    Role = NormalizeRole(a.Role),
                    Department = a.Department
                })
                .Take(4)
                .ToList();
        }
    }
}