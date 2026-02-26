"""Debug HHC tree structure."""
import sys, os, tempfile
sys.stdout.reconfigure(encoding='utf-8')

test_dir = os.path.join(tempfile.gettempdir(), 'chm_extract_test')
hhc_path = os.path.join(test_dir, 'ODBCJet.hhc')
with open(hhc_path, encoding='utf-8-sig', errors='replace') as f:
    content = f.read()

from bs4 import BeautifulSoup
soup = BeautifulSoup(content, 'html.parser')

def dump_tree(elem, depth=0):
    if hasattr(elem, 'name') and elem.name:
        attrs = ''
        if elem.name == 'param':
            attrs = f" name={elem.get('name','')!r} value={elem.get('value','')!r}"
        elif elem.name == 'object':
            attrs = f" type={elem.get('type','')!r}"
        print('  '*depth + f'<{elem.name}{attrs}>')
        if depth < 4:
            for c in elem.children:
                dump_tree(c, depth+1)

print("Document tree (first 4 levels):")
dump_tree(soup, 0)
print()

# Try a different approach: find ALL objects with text/sitemap type
all_objects = soup.find_all('object', attrs={'type': 'text/sitemap'})
print(f"Total sitemap objects: {len(all_objects)}")
for obj in all_objects[:5]:
    params = {p.get('name','').lower(): p.get('value','') for p in obj.find_all('param')}
    print(f"  Name={params.get('name','?')!r}  Local={params.get('local','(none)')!r}")
