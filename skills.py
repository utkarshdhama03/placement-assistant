"""Find skills in text, without any AI, and compare a job with my resume."""

import re
from functools import lru_cache

# name: pattern. Names that are also English words need a separator after them.
_LISTED = r"(?=\s*(?:[,/;|)]|$|\n)|\s+(?:programming|language)\b)"
_SKILLS = {
    "Python": r"python",
    "Java": r"java",
    "JavaScript": r"javascript|js|es6",
    "TypeScript": r"typescript",
    "C": rf"(?-i:C){_LISTED}",
    "C++": r"c\+\+",
    "C#": r"c#",
    "Go": rf"golang|(?-i:Go){_LISTED}",
    "R": rf"(?-i:R){_LISTED}",
    "Rust": r"(?-i:Rust)",
    "Kotlin": r"kotlin",
    "Scala": r"scala",
    "PHP": r"php",
    "Ruby": r"ruby(?:\s+on\s+rails)?",
    "Bash": r"bash|shell\s+script(?:s|ing)?",
    "HTML": r"html5?",
    "CSS": r"css3?",
    "SQL": r"sql",
    "MySQL": r"mysql",
    "PostgreSQL": r"postgres(?:ql)?",
    "SQLite": r"sqlite",
    "MongoDB": r"mongo\s?db",
    "Redis": r"redis",
    "Elasticsearch": r"elastic\s?search",
    "NoSQL": r"nosql",
    "Machine learning": r"machine\s+learning|ml",
    "Deep learning": r"deep\s+learning",
    "NLP": r"nlp|natural\s+language\s+processing",
    "Computer vision": r"computer\s+vision",
    "Generative AI": r"gen(?:erative)?[\s-]?ai",
    "LLMs": r"llms?|large\s+language\s+models?",
    "RAG": r"rag|retrieval[\s-]augmented(?:\s+generation)?",
    "AI agents": r"(?:ai|llm)\s+agents?|agentic(?:\s+\w+)?|multi[\s-]agent",
    "Prompt engineering": r"prompt\s+engineering",
    "Fine-tuning": r"fine[\s-]?tun(?:e|ed|ing)",
    "LangChain": r"lang\s?chain",
    "LangGraph": r"lang\s?graph",
    "LlamaIndex": r"llama\s?index",
    "Hugging Face": r"hugging\s?face",
    "Vector databases": r"vector\s+(?:databases?|dbs?|stores?|search)|pinecone|faiss|chroma(?:db)?|weaviate|qdrant|milvus",
    "PyTorch": r"pytorch",
    "TensorFlow": r"tensor\s?flow",
    "Keras": r"keras",
    "scikit-learn": r"scikit[\s-]?learn|sklearn",
    "Pandas": r"pandas",
    "NumPy": r"numpy",
    "OpenCV": r"opencv",
    "Statistics": r"statistics|statistical\s+(?:analysis|model\w*)",
    "MLOps": r"mlops|mlflow|kubeflow",
    "Spark": r"(?:apache\s+)?spark|pyspark",
    "Kafka": r"kafka",
    "Airflow": r"airflow",
    "Django": r"django",
    "Flask": r"flask",
    "FastAPI": r"fast\s?api",
    "Spring": r"spring(?:\s?boot)",
    "Node.js": r"node(?:\.js|js)",
    "React": r"react(?:\.?js)?",
    "Angular": r"angular(?:js)?",
    "Next.js": r"next\.?js",
    "REST APIs": r"rest(?:ful)?(?:\s+|-)apis?|(?-i:REST)",
    "GraphQL": r"graphql",
    "gRPC": r"grpc",
    "Microservices": r"micro[\s-]?services?",
    "Distributed systems": r"distributed\s+systems?",
    "System design": r"system\s+design",
    "Data structures": r"data\s+structures?|dsa",
    "Algorithms": r"algorithms?",
    "OOP": r"oops?|object[\s-]oriented(?:\s+\w+)?",
    "Git": r"git|github",
    "Docker": r"docker",
    "Kubernetes": r"kubernetes|k8s",
    "CI/CD": r"ci\s?/\s?cd",
    "Linux": r"linux|unix",
    "AWS": r"aws|amazon\s+web\s+services",
    "GCP": r"gcp|google\s+cloud(?:\s+platform)?",
    "Azure": r"azure",
    "Terraform": r"terraform",
    "Power BI": r"power\s?bi",
    "Tableau": r"tableau",
    "Excel": r"(?-i:Excel)",
}
_COMPILED = {
    name: re.compile(rf"(?<![\w.#+-])(?:{pattern})(?![\w#+])", re.IGNORECASE)
    for name, pattern in _SKILLS.items()
}


def term_pattern(term: str) -> re.Pattern:
    """Match a term as whole words, with a space or a hyphen between them."""
    words = r"[\s-]+".join(re.escape(word) for word in re.split(r"[\s-]+", term.strip()))
    return re.compile(rf"(?<!\w){words}(?!\w)", re.IGNORECASE)


@lru_cache(maxsize=2000)  # reading a long description takes a moment
def find_skills(text: str) -> tuple[str, ...]:
    """Return the known skills that the text names, in the order listed above."""
    return tuple(name for name, pattern in _COMPILED.items() if pattern.search(text))


def compare_skills(
    job_text: str, resume_text: str, my_skills: tuple[str, ...]
) -> tuple[list[str], list[str]]:
    """Return (skills of mine the job names, skills it names that I do not list)."""
    mine = set(find_skills(resume_text))
    wanted = find_skills(job_text)
    matched = [name for name in wanted if name in mine]
    # Skills in my resume that the list above does not know.
    for skill in my_skills:
        if len(skill) > 2 and not find_skills(skill):
            if term_pattern(skill).search(job_text):
                matched.append(skill)
    return matched, [name for name in wanted if name not in mine]
