from dataclasses import dataclass


@dataclass(frozen=True)
class Plan:
    name: str
    months: int
    cents: int


PLANS = {
    "mensal": Plan("Mensal", 1, 3900),
    "semestral": Plan("Semestral", 6, 19800),
    "anual": Plan("Anual", 12, 34800),
}

# O conteúdo só é entregue pela rota autenticada da biblioteca.
LESSONS = [
    {
        "area": "Ciência",
        "title": "Por que vemos fases na Lua?",
        "text": "O Sol ilumina sempre metade da Lua. Ao longo da órbita lunar, vemos da Terra "
        "frações diferentes dessa metade iluminada. Na Lua cheia, a face voltada para nós "
        "recebe luz quase por inteiro. Um eclipse lunar exige um alinhamento mais preciso, "
        "em que a Lua atravessa a sombra da Terra.",
    },
    {
        "area": "Filosofia",
        "title": "O que torna um argumento válido?",
        "text": "Um argumento dedutivo é válido quando é impossível que suas premissas sejam "
        "verdadeiras e a conclusão seja falsa. Considere duas premissas. Todo quadrado tem "
        "quatro lados. Esta figura é um quadrado. Segue-se que esta figura tem quatro lados. "
        "A validade depende da relação entre as frases. Para confiar na conclusão, precisamos "
        "também verificar as premissas.",
    },
    {
        "area": "Matemática",
        "title": "Como reconhecer uma progressão?",
        "text": "Na sequência 3, 7, 11, 15, cada termo aumenta quatro unidades. A diferença "
        "constante caracteriza uma progressão aritmética. O décimo termo vale 3 + 9 × 4 = 39. "
        "Já na sequência 3, 6, 12, 24, o fator entre termos é constante. Essa é uma "
        "progressão geométrica, cujo décimo termo vale 3 × 2⁹ = 1536.",
    },
]
