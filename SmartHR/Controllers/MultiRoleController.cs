using Azure;
using Microsoft.AspNetCore.Mvc;


public class MultiRoleController : Controller
{
    private readonly IMultiRoleService _multiRoleService;

    public MultiRoleController(IMultiRoleService multiRoleService)
    {
        _multiRoleService = multiRoleService;
    }

    private IActionResult? CheckAccess(string requiredRole)
    {
        Response.Headers["Cache-Control"] = "no-store, no-cache";
        Response.Headers["Pragma"] = "no-cache";
        Response.Headers["Expires"] = "0";

        var role = HttpContext.Session.GetString("SmartHR_Role");
        var userName = HttpContext.Session.GetString("SmartHR_UserName");
        var identifier = HttpContext.Session.GetString("SmartHR_Identifier");

        if (string.IsNullOrWhiteSpace(role) ||
            string.IsNullOrWhiteSpace(userName) ||
            string.IsNullOrWhiteSpace(identifier))
        {
            HttpContext.Session.Clear();
            return RedirectToAction("Login", "Dashboard");
        }

        if (!string.Equals(role, requiredRole,
                StringComparison.OrdinalIgnoreCase) &&
            !string.Equals(role, "Admin",
                StringComparison.OrdinalIgnoreCase))
        {
            return StatusCode(403,
                "ليس لديك صلاحية للوصول إلى هذه الصفحة.");
        }

        return null;
    }

    // بوابة الموظف
    [HttpGet]
    public IActionResult Employee()
    {
        var denied = CheckAccess("Employee");

        if (denied != null)
            return denied;

        var employeeName = HttpContext.Session
            .GetString("SmartHR_UserName")!;

        var model = _multiRoleService
            .BuildEmployeeDashboard(employeeName);

        return View(model);
    }

    // بوابة المدير
    [HttpGet]
    public IActionResult Manager()
    {
        var denied = CheckAccess("Manager");

        if (denied != null)
            return denied;

        var managerName = HttpContext.Session
            .GetString("SmartHR_UserName")!;

        var model = _multiRoleService
            .BuildManagerDashboard(managerName);

        return View(model);
    }

    // بوابة الموارد البشرية
    [HttpGet]
    public IActionResult HR()
    {
        var denied = CheckAccess("HR");

        if (denied != null)
            return denied;

        var model = _multiRoleService.BuildHrDashboard();

        return View(model);
    }

    // الصفحة العامة
    [HttpGet]
    public IActionResult PublicVisitor()
    {
        var model = _multiRoleService.BuildPublicVisitorView();
        return View(model);
    }
}