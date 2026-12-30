using System;
using System.Collections.Generic;
using System.IO;
using System.Linq;
using System.Reflection;
using System.Text.Json;
using AutobiographicMemory;
using EmotionalAppraisal;
using EmotionalAppraisal.DTOs;
using EmotionalAppraisal.OCCModel;
using KnowledgeBase;
using WellFormedNames;

public static class HuijiFatimaBridge
{
    private const string EngineName = "FAtiMA-Toolkit EmotionalAppraisal netstandard2.0";
    private const double EmotionThreshold = 3.0;

    private static EmotionalAppraisalAsset BuildAsset()
    {
        var asset = new EmotionalAppraisalAsset();
        asset.AddEmotionDisposition(new EmotionDispositionDTO { Emotion = OCCEmotionType.Joy.Name, Threshold = 3, Decay = 2 });
        asset.AddEmotionDisposition(new EmotionDispositionDTO { Emotion = OCCEmotionType.Distress.Name, Threshold = 3, Decay = 2 });
        asset.AddOrUpdateAppraisalRule(new AppraisalRuleDTO
        {
            EventMatchingTemplate = (Name)"Event(Action-End,*,G2_GoalProgress,*)",
            Conditions = new Conditions.DTOs.ConditionSetDTO(),
            AppraisalVariables = new AppraisalVariables(new List<AppraisalVariableDTO> { new AppraisalVariableDTO { Name = OCCAppraisalVariables.DESIRABILITY, Value = (Name)"10" } })
        });
        asset.AddOrUpdateAppraisalRule(new AppraisalRuleDTO
        {
            EventMatchingTemplate = (Name)"Event(Action-End,*,G2_GoalThreat,*)",
            Conditions = new Conditions.DTOs.ConditionSetDTO(),
            AppraisalVariables = new AppraisalVariables(new List<AppraisalVariableDTO> { new AppraisalVariableDTO { Name = OCCAppraisalVariables.DESIRABILITY, Value = (Name)"-10" } })
        });
        return asset;
    }

    private static bool IsSignal(string signal)
    {
        return signal == "progress" || signal == "threat" || signal == "neutral";
    }

    private static List<Name> EventFor(string signal)
    {
        string eventName = signal == "progress" ? "Event(Action-End,Matt,G2_GoalProgress,Sarah)" : "Event(Action-End,Matt,G2_GoalThreat,Sarah)";
        return new List<Name> { (Name)eventName };
    }

    private static List<Dictionary<string, object>> ReadEmotions(ConcreteEmotionalState state)
    {
        var emotions = new List<Dictionary<string, object>>();
        foreach (var e in state.GetAllEmotions().OrderBy(x => x.EmotionType, StringComparer.Ordinal))
        {
            emotions.Add(new Dictionary<string, object>
            {
                ["type"] = e.EmotionType,
                ["intensity"] = Math.Round((double)e.Intensity, 5),
                ["valence"] = e.Valence.ToString()
            });
        }
        return emotions;
    }

    private static void Emit(Dictionary<string, object> result)
    {
        Console.WriteLine(JsonSerializer.Serialize(result));
    }

    public static int Main(string[] args)
    {
        try
        {
            if (args.Length == 2 && args[0] == "--input") return RunComplex(args[1]);
            if (args.Length == 1 && IsSignal(args[0])) return RunSimple(args[0]);
            return 2;
        }
        catch (Exception ex)
        {
            Console.Error.WriteLine(ex.ToString());
            return 1;
        }
    }

    private static int RunSimple(string signal)
    {
        var emotions = new List<Dictionary<string, object>>();
        double mood = 0.0;
        if (signal != "neutral")
        {
            var asset = BuildAsset();
            var state = new ConcreteEmotionalState();
            asset.AppraiseEvents(EventFor(signal), state, new AM(), new KB((Name)"Matt"), null);
            mood = Math.Round((double)state.Mood, 5);
            emotions = ReadEmotions(state);
        }
        Emit(new Dictionary<string, object> { ["engine"] = EngineName, ["signal"] = signal, ["emotions"] = emotions, ["mood"] = mood });
        return 0;
    }

    private static void RebuildPrior(EmotionalAppraisalAsset asset, ConcreteEmotionalState state, List<Dictionary<string, object>> priorEmotions, double priorMood)
    {
        foreach (var em in priorEmotions)
        {
            string type = (string)em["type"];
            string sig = type == "Joy" ? "progress" : type == "Distress" ? "threat" : null;
            if (sig == null) throw new InvalidOperationException("unsupported prior emotion type: " + type);
            asset.AppraiseEvents(EventFor(sig), state, new AM(), new KB((Name)"Matt"), null);
        }
        foreach (var em in priorEmotions)
        {
            string type = (string)em["type"];
            double targetIntensity = Convert.ToDouble(em["intensity"]);
            var active = state.GetAllEmotions().FirstOrDefault(e => e.EmotionType == type);
            if (active == null) continue;
            var setter = active.GetType().GetMethod("SetIntensity", BindingFlags.NonPublic | BindingFlags.Public | BindingFlags.Instance);
            if (setter == null) throw new MissingMethodException("FAtiMA ActiveEmotion.SetIntensity not found");
            // FAtiMA stores the pre-threshold potential in SetIntensity; intensity = potential - threshold.
            setter.Invoke(active, new object[] { (float)(targetIntensity + EmotionThreshold), 0UL });
        }
        state.Mood = (float)priorMood;
    }

    private static int RunComplex(string inputFile)
    {
        using var doc = JsonDocument.Parse(File.ReadAllText(inputFile));
        var root = doc.RootElement;
        string signal = root.GetProperty("signal").GetString();
        if (!IsSignal(signal)) return 2;
        int elapsed = root.TryGetProperty("elapsed_ticks", out var et) ? et.GetInt32() : 0;
        if (elapsed < 0) elapsed = 0;
        var asset = BuildAsset();
        var state = new ConcreteEmotionalState();
        bool hasPrior = root.TryGetProperty("prior", out var pe) && pe.ValueKind == JsonValueKind.Object;
        List<Dictionary<string, object>> priorEmotions = new List<Dictionary<string, object>>();
        if (hasPrior)
        {
            double priorMood = pe.TryGetProperty("mood", out var pm) ? pm.GetDouble() : 0.0;
            if (pe.TryGetProperty("emotions", out var ems) && ems.ValueKind == JsonValueKind.Array)
            {
                foreach (var em in ems.EnumerateArray())
                {
                    priorEmotions.Add(new Dictionary<string, object>
                    {
                        ["type"] = em.GetProperty("type").GetString(),
                        ["intensity"] = em.GetProperty("intensity").GetDouble()
                    });
                }
            }
            RebuildPrior(asset, state, priorEmotions, priorMood);
        }
        Dictionary<string, object> priorDecayed = null;
        if (hasPrior)
        {
            state.Decay((ulong)elapsed);
            priorDecayed = new Dictionary<string, object>
            {
                ["mood"] = Math.Round((double)state.Mood, 5),
                ["emotions"] = ReadEmotions(state),
                ["elapsed_ticks"] = elapsed
            };
        }
        if (signal != "neutral")
        {
            asset.AppraiseEvents(EventFor(signal), state, new AM(), new KB((Name)"Matt"), null);
        }
        var result = new Dictionary<string, object>
        {
            ["engine"] = EngineName,
            ["signal"] = signal,
            ["elapsed_ticks"] = elapsed,
            ["prior_decayed"] = priorDecayed,
            ["emotions"] = ReadEmotions(state),
            ["mood"] = Math.Round((double)state.Mood, 5)
        };
        Emit(result);
        return 0;
    }
}
