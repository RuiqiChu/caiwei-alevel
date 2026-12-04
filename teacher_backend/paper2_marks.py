"""High-confidence checks for the pilot's six official marking points."""

from decimal import Decimal, ROUND_HALF_UP
import re


NUMBER = r'\d{1,12}(?:\.\d{1,12})?'
FINAL_NEWTONS = re.compile(r'(?:^|=)\s*(' + NUMBER + r')\s*(?:N|newtons?)?[.]?\s*$', re.I)
MULTIPLY = r'\s*[x×*]\s*'
FORCE_MOMENT = re.compile(r'\bF' + MULTIPLY + r'(' + NUMBER + r')', re.I)
WEIGHT_MOMENT = re.compile(r'^(' + NUMBER + ')' + MULTIPLY + r'(' + NUMBER + r')$', re.I)
DIRECTION_TOTALS = re.compile(
    r'(?:sum|total)\b.*?\b(?:clockwise|cw)\s+moments?\s+about\s+(?:the pivot|a point|the point)'
    r'\s*(?:=|equals?|is equal to)\s*.*?\b(?:sum|total)\b.*?\b'
    r'(?:anti[ -]?clockwise|counter[ -]?clockwise|acw)\s+moments?\s+about\s+(?:the same (?:point|pivot)|the pivot)',
    re.I,
)
EQUILIBRIUM_CONDITION = re.compile(
    r'equilibrium|angular acceleration|balanced|does not rotate|not rotat|no rotation|steady rotation', re.I,
)
EXPLICIT_EQUILIBRIUM = re.compile(r'^\s*(?:in|at)\s+(?:rotational\s+)?equilibrium\b', re.I)
EXPLICIT_MOMENT = re.compile(
    r'^\s*(?:moment\s*=\s*)?(?:the\s+)?force' + MULTIPLY + r'(?:the\s+)?perpendicular distance'
    r'(?:\s+from\s+(?:the\s+)?(?:pivot|point)\s+to\s+(?:the\s+)?line of action'
    r'(?:\s+of\s+(?:the\s+)?force)?)?[.]?\s*$', re.I,
)


def final_newtons(text):
    last_line = next((line.strip() for line in reversed(text.splitlines()) if line.strip()), '')
    match = FINAL_NEWTONS.search(last_line)
    return Decimal(match[1]) if match else None


def two_significant(value):
    return value.quantize(Decimal(1).scaleb(value.adjusted() - 1), rounding=ROUND_HALF_UP)


def carried_moment(text, previous, arm_pairs):
    if previous is None or previous <= 0:
        return False
    for line in text.splitlines():
        sides = line.strip().split('=')
        if len(sides) != 2:
            continue
        left, right = (side.strip() for side in sides)
        if not FORCE_MOMENT.fullmatch(left):
            left, right = right, left
        force, weight = FORCE_MOMENT.fullmatch(left), WEIGHT_MOMENT.fullmatch(right)
        if (force and weight and Decimal(weight[1]) == previous
                and (Decimal(force[1]), Decimal(weight[2])) in arm_pairs):
            return True
    return False


def apply_verified_rules(outcomes, transcript, previous_part, rules):
    if not rules:
        return

    def award(id_, earned, reason):
        outcomes[id_] = {'earned': earned, 'reason': reason}

    if 'a-1' in outcomes and EXPLICIT_MOMENT.search(transcript):
        award('a-1', True, '写出了力与垂直距离的乘积，符合这一定义的给分点。')

    if 'b-i-2' in outcomes and DIRECTION_TOTALS.search(' '.join(transcript.split())):
        award('b-i-2', True, '写出了绕同一点的总顺时针力矩等于总逆时针力矩。')
        if EXPLICIT_EQUILIBRIUM.search(transcript):
            award('b-i-1', True, '明确写出了等式成立的转动平衡条件。')
        elif not EQUILIBRIUM_CONDITION.search(transcript):
            award('b-i-1', False, '还需说明该等式成立的条件是转动平衡。')

    value = final_newtons(transcript)
    if 'b-ii-1' in outcomes and value is not None:
        correct = two_significant(value) == Decimal(rules['weight'])
        award('b-ii-1', correct, f"数值按评分标准的有效数字取整后为 {rules['weight']} N。" if correct
              else f"垂直于活板的重量分量应由 {rules['weight_method']} 求得，结果取 {rules['weight']} N。")
    if 'b-iii-2' not in outcomes:
        return
    previous = final_newtons(previous_part['transcription']) if previous_part and not previous_part['needs_review'] else None
    arm_pairs = {(Decimal(force), Decimal(weight)) for force, weight in rules['arm_pairs']}
    followthrough = carried_moment(transcript, previous, arm_pairs)
    if value is not None and two_significant(value) == Decimal(rules['force']):
        award('b-iii-2', True, f"最终数值符合评分标准的 {rules['force']} N。")
    elif followthrough and value is not None and two_significant(value) == two_significant(previous * Decimal(rules['carry_ratio'])):
        award('b-iii-2', True, '正确使用前一问结果求出力的大小，按误差延续给 A1。')
    if outcomes['b-iii-2']['earned']:
        award('b-iii-1', True, '答案分已获，按 MS 同时给 C1。')
    elif followthrough or any(
            match and Decimal(match[1]) in {force for force, _ in arm_pairs}
            for match in (FORCE_MOMENT.fullmatch(line.strip()) for line in transcript.splitlines())):
        award('b-iii-1', True, '写出了评分标准接受的力矩式，给 C1。')
