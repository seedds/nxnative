// Runs one of the fixtures compiled into this program: dotnet TranslatorFixtures.dll <name> [its arguments]
using System;

static class Fixtures
{
    static int Main(string[] args)
    {
        string[] rest = args.Length > 0 ? args[1..] : args;
        switch (args.Length > 0 ? args[0] : "")
        {
            case "goto_conditions": return GotoConditionsFixture.Main(rest);
            case "native_functions": return NativeFunctionsFixture.Main(rest);
            case "ast_optimizer": return AstOptimizerFixture.Main(rest);
            case "rt_surfaces": return RtSurfacesFixture.Main(rest);
            case "rt_control_flow": return ControlFlowFixture.Main();
            default: Console.Error.WriteLine("usage: TranslatorFixtures <fixture> [arguments]"); return 2;
        }
    }
}
