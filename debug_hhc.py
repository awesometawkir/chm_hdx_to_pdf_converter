"""Debug HHC parsing."""
import sys, os, tempfile, re
sys.stdout.reconfigure(encoding='utf-8')

# Get the HHC content from the already-extracted test dir
test_dir = os.path.join(tempfile.gettempdir(), 'chm_extract_test')
hhc_path = os.path.join(test_dir, 'ODBCJet.hhc')
with open(hhc_path, encoding='utf-8-sig', errors='replace') as f:
    content = f.read()

print(f"HHC length: {len(content)}")
print()

# Check how BS4 parses the first LI/UL structure
from bs4 import BeautifulSoup
soup = BeautifulSoup(content, 'html.parser')

top_ul = soup.find('ul')
children = list(top_ul.children)
print(f"Top-level UL direct children ({len(children)} total):")
for i, child in enumerate(children[:20]):
    if hasattr(child, 'name') and child.name:
        print(f"  [{i}] <{child.name}> tag")
        if child.name == 'li':
            # Check what's inside this li
            li_children = [c for c in child.children if hasattr(c, 'name') and c.name]
            print(f"       li contains: {[c.name for c in li_children]}")
print()

# Count items at each depth
def count_depth(ul_elem, depth=0):
    items = []
    for li in ul_elem.find_all('li', recursive=False):
        obj = li.find('object', attrs={'type': 'text/sitemap'})
        if obj:
            name = local = None
            for p in obj.find_all('param'):
                n = (p.get('name') or '').lower()
                v = p.get('value') or ''
                if n == 'name': name = v
                elif n == 'local': local = v
            if name:
                items.append({'title': name[:40], 'file': local, 'depth': depth})
        # Try nested UL - inside li
        sub = li.find('ul', recursive=False)
        if not sub:
            sub = li.find_next_sibling('ul')
        if sub:
            items.extend(count_depth(sub, depth + 1))
    return items

all_items = count_depth(top_ul)
print(f"Total parsed items (with sibling UL fix): {len(all_items)}")
for item in all_items[:10]:
    print(f"  {'  '*item['depth']}{item['title']} -> {item['file']}")

# Count just Local params with regex
locals_regex = re.findall(r"<param[^>]+name=['\"]Local['\"][^>]*value=['\"]([^'\"]+)['\"]", content, re.I)
print(f"\nRegex Local params count: {len(locals_regex)}")
