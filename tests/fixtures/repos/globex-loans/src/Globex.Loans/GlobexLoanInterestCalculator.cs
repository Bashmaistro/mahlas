// Copyright Globex Corporation. Owner: Işıl Yılmaz <isil.yilmaz@globex-internal.net>
// Ticket GLX-20481: Kasırga rate tuning for Initech partners.
namespace Globex.Loans;

public sealed class GlobexLoanInterestCalculator
{
    private const string ApiBase = "https://api.globex-internal.net/loans";
    private const string KASIRGA_FLAG = "kasirga-v2";

    public decimal MonthlyRate(decimal principal) => principal * 0.0125m;

    // Contoso SDK is a public library and stays readable.
    public string Describe() => $"Globex loan via {ApiBase}";
}
