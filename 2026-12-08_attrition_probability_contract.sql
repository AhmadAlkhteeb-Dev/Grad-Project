/*
   Safe, non-destructive migration for SQL batch prediction.
   Run this in HR_SmartAnalyticsDB after the core tables, view and procedure exist.
   Python sends RiskProbability as a 0..1 fraction; this procedure stores 0..100.
*/
USE [HR_SmartAnalyticsDB];
GO

CREATE OR ALTER PROCEDURE dbo.sp_SaveAttritionPrediction
    @EmployeeId INT,
    @RiskProbability DECIMAL(7, 4),
    @RiskLevel NVARCHAR(20),
    @PrimaryReason NVARCHAR(250) = NULL,
    @SuggestedAction NVARCHAR(250) = NULL,
    @ModelVersion NVARCHAR(50) = 'v2026-11-27-2'
AS
BEGIN
    SET NOCOUNT ON;

    IF @RiskProbability IS NULL OR @RiskProbability < 0 OR @RiskProbability > 100
    BEGIN
        THROW 51000, 'RiskProbability must be between 0 and 100, as a fraction or percent.', 1;
    END;

    -- Python sends a fraction. The range also permits percentage callers above 1.
    IF @RiskProbability > 0 AND @RiskProbability <= 1
        SET @RiskProbability = @RiskProbability * 100.0;

    SET @RiskLevel = LOWER(LTRIM(RTRIM(@RiskLevel)));
    IF @RiskLevel NOT IN ('low', 'medium', 'high')
    BEGIN
        THROW 51001, 'RiskLevel must be low, medium, or high.', 1;
    END;

    UPDATE dbo.AttritionPredictions
    SET IsLatest = 0
    WHERE EmployeeId = @EmployeeId AND IsLatest = 1;

    INSERT INTO dbo.AttritionPredictions (
        EmployeeId, ModelVersion, RiskProbability, RiskLevel,
        PrimaryReason, SuggestedAction, PredictionDate, IsLatest
    )
    VALUES (
        @EmployeeId, @ModelVersion, @RiskProbability, @RiskLevel,
        @PrimaryReason, @SuggestedAction, GETDATE(), 1
    );
END;
GO
