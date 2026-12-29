#nullable enable
using System;
using System.Collections.Generic;
using System.Linq;
using System.Security.Cryptography;
using System.Text;
using Microsoft.AspNetCore.Identity;
using Microsoft.EntityFrameworkCore;
using Microsoft.Extensions.Hosting;
using SmartHR.Controllers;
using SmartHR.Data;
using SmartHR_Platform.Models;
using DbEmployee = SmartHR.Models.Employee;

namespace SmartHR_Platform.Controllers
{
    public interface IAuthService
    {
        AuthenticatedUserSession? Authenticate(string identifier, string password);
        IReadOnlyList<AuthenticatedUserSession> GetDemoAccounts();
    }

    public sealed class AuthService : IAuthService
    {
        private readonly AppDbContext _dbContext;
        private readonly bool _development;
        private readonly PasswordHasher<DbEmployee> _hasher = new();

        public AuthService(AppDbContext dbContext, IHostEnvironment? environment = null)
        {
            _dbContext = dbContext;
            _development = environment?.IsDevelopment() == true;
        }

        // تبقى الدالة للتوافق مع الواجهات السابقة دون عرض حسابات الموظفين.
        public IReadOnlyList<AuthenticatedUserSession> GetDemoAccounts()
            => Array.Empty<AuthenticatedUserSession>();

        public AuthenticatedUserSession? Authenticate(string identifier, string password)
        {
            if (string.IsNullOrWhiteSpace(identifier) || string.IsNullOrWhiteSpace(password))
                return null;

            string login = identifier.Trim();
            if (login.Length > 150) return null;

            // افحص الالتباس قبل فحص حالة الحساب، حتى لا يختار النظام شخصاً آخر.
            string key = login.ToLowerInvariant();
            var matches = _dbContext.Employees
                .AsNoTracking()
                .Include(e => e.Department)
                .Where(e => e.EmployeeCode.ToLower() == key ||
                            e.Email.ToLower() == key ||
                            e.FullName.ToLower() == key)
                .Take(2)
                .ToList();

            if (matches.Count != 1) return null;

            var employee = matches[0];
            if (!string.Equals(employee.Status, "Active", StringComparison.OrdinalIgnoreCase) ||
                string.IsNullOrWhiteSpace(employee.EmployeeCode) ||
                string.IsNullOrWhiteSpace(employee.FullName))
                return null;

            // تطابق قواعد التحقق في DashboardService.BindSession.
            if (!string.Equals(employee.EmployeeCode, login, StringComparison.OrdinalIgnoreCase) &&
                !string.Equals(employee.Email, login, StringComparison.OrdinalIgnoreCase) &&
                !string.Equals(employee.FullName, login, StringComparison.OrdinalIgnoreCase))
                return null;

            string role = MultiRoles.Key(employee.Role);
            if (string.IsNullOrEmpty(role) || !VerifyPassword(employee, password))
                return null;

            return new AuthenticatedUserSession
            {
                Identifier = employee.EmployeeCode.Trim(),
                DisplayName = employee.FullName.Trim(),
                Role = role,
                Department = SanitizeDepartmentName(employee.Department?.DepartmentName)
            };
        }

        private static string SanitizeDepartmentName(string? departmentName)
        {
            var trimmed = departmentName?.Trim();
            return string.IsNullOrWhiteSpace(trimmed) ? "غير محدد" : trimmed;
        }

        private bool VerifyPassword(DbEmployee employee, string password)
        {
            string? stored = employee.PasswordHash;
            if (string.IsNullOrWhiteSpace(stored)) return false;

            // توافق مؤقت مع بيانات التطوير المحلية فقط. لا تُقبل القيمة المخزنة كاملة.
            const string legacyPrefix = "HASH_";
            if (stored.StartsWith(legacyPrefix, StringComparison.OrdinalIgnoreCase))
            {
                if (!_development || stored.Length <= legacyPrefix.Length) return false;
                string expected = stored[legacyPrefix.Length..];
                return CryptographicOperations.FixedTimeEquals(
                    Encoding.UTF8.GetBytes(expected), Encoding.UTF8.GetBytes(password));
            }

            try
            {
                var result = _hasher.VerifyHashedPassword(employee, stored, password);
                return result is PasswordVerificationResult.Success
                    or PasswordVerificationResult.SuccessRehashNeeded;
            }
            catch (FormatException)
            {
                // قيمة تالفة في قاعدة البيانات، يرفض النظام الدخول.
                return false;
            }
            catch (CryptographicException)
            {
                return false;
            }
        }
    }
}