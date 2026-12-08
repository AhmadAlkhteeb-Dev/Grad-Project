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
                DisplayName = "أحمد الخطيب",
                Role = "Admin",
                Department = "IT & Security"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-002",
                DisplayName = "سارة العلي",
                Role = "HR",
                Department = "Human Resources"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-003",
                DisplayName = "خالد المنصور",
                Role = "Manager",
                Department = "Sales"
            },
            new AuthenticatedUserSession
            {
                Identifier = "EMP-004",
                DisplayName = "عمر الخطيب",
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

        private static string CleanDisplayName(string? rawName, string fallbackName)
        {
            if (string.IsNullOrWhiteSpace(rawName))
                return fallbackName;

            var cleanedChars = rawName
                .Where(c =>
                    !char.IsControl(c) &&
                    c != '\uFFFD' &&
                    (char.IsLetterOrDigit(c) || char.IsWhiteSpace(c)))
                .ToArray();

            var cleaned = string.Join(" ", new string(cleanedChars)
                .Split(' ', StringSplitOptions.RemoveEmptyEntries));

            bool hasCorruptedGlyphs = cleaned.Any(c =>
                !char.IsWhiteSpace(c) &&
                !char.IsDigit(c) &&
                !((c >= '\u0600' && c <= '\u06FF') ||
                  (c >= '\u0750' && c <= '\u077F') ||
                  (c >= '\u08A0' && c <= '\u08FF') ||
                  (c >= 'A' && c <= 'Z') ||
                  (c >= 'a' && c <= 'z')));

            if (string.IsNullOrWhiteSpace(cleaned) || hasCorruptedGlyphs)
                return fallbackName;

            return cleaned;
        }

        private static string GetFallbackNameByRoleOrCode(string? role, string? code)
        {
            var normalizedCode = (code ?? string.Empty).Trim().ToUpperInvariant();
            if (normalizedCode == "EMP-001") return "أحمد الخطيب";
            if (normalizedCode == "EMP-002") return "سارة العلي";
            if (normalizedCode == "EMP-003") return "خالد المنصور";
            if (normalizedCode == "EMP-004") return "عمر الخطيب";

            return (role ?? string.Empty).Trim().ToLowerInvariant() switch
            {
                "admin" or "administrator" or "مدير النظام" => "مدير النظام",
                "hr" or "human resources" or "موارد بشرية" => "مسؤول الموارد البشرية",
                "manager" or "مدير" or "مدير مباشر" => "المدير المباشر",
                _ => "موظف"
            };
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

            if (employee.PasswordHash.StartsWith("HASH_", StringComparison.OrdinalIgnoreCase))
            {
                var expectedDevPass = employee.PasswordHash["HASH_".Length..];
                return providedPassword == expectedDevPass || providedPassword == employee.PasswordHash;
            }

            var result = _passwordHasher.VerifyHashedPassword(employee, employee.PasswordHash, providedPassword);
            return result is PasswordVerificationResult.Success or PasswordVerificationResult.SuccessRehashNeeded;
        }

        public AuthenticatedUserSession? Authenticate(string identifier, string password)
        {
            if (string.IsNullOrWhiteSpace(identifier) || string.IsNullOrWhiteSpace(password))
                return null;

            var normalizedId = identifier.Trim();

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

                var safeName = CleanDisplayName(
                    dbEmployee.FullName,
                    GetFallbackNameByRoleOrCode(dbEmployee.Role, dbEmployee.EmployeeCode)
                );

                return new AuthenticatedUserSession
                {
                    Identifier = dbEmployee.EmployeeCode,
                    DisplayName = safeName,
                    Role = NormalizeRole(dbEmployee.Role),
                    Department = CleanDisplayName(dbEmployee.Department?.DepartmentName, "General")
                };
            }

            var demoUser = _demoUsers.FirstOrDefault(u =>
                u.Identifier.Equals(normalizedId, StringComparison.OrdinalIgnoreCase) ||
                u.DisplayName.Equals(normalizedId, StringComparison.OrdinalIgnoreCase));

            if (demoUser != null &&
                _demoPasswords.TryGetValue(demoUser.Identifier, out var expectedPass) &&
                password == expectedPass)
            {
                var safeName = CleanDisplayName(
                    demoUser.DisplayName,
                    GetFallbackNameByRoleOrCode(demoUser.Role, demoUser.Identifier)
                );

                return new AuthenticatedUserSession
                {
                    Identifier = demoUser.Identifier,
                    DisplayName = safeName,
                    Role = NormalizeRole(demoUser.Role),
                    Department = CleanDisplayName(demoUser.Department, "General")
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
                .Select(a =>
                {
                    var normalizedRole = NormalizeRole(a.Role);
                    return new AuthenticatedUserSession
                    {
                        Identifier = a.Identifier,
                        DisplayName = CleanDisplayName(a.DisplayName, GetFallbackNameByRoleOrCode(normalizedRole, a.Identifier)),
                        Role = normalizedRole,
                        Department = CleanDisplayName(a.Department, "General")
                    };
                })
                .Take(4)
                .ToList();
        }
    }
}
